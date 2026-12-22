"""An administrator's read-only timeline for one exact workspace lease."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Query, Response
from pydantic import field_serializer
from sqlalchemy import (
    Select,
    SQLColumnExpression,
    and_,
    case,
    exists,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session

from app.api.admin_workspaces import (
    AdminUser,
    AdminWorkspaceLeaseResponse,
    DBSession,
    HistoricalTargetResponse,
    SettingsDependency,
    _lease_response,
    _lease_select,
    _release_delivery,
)
from app.api.errors import AppError
from app.api.file_transfer_audit import observed_bytes, safe_transfer_reason
from app.api.schema import ApiModel
from app.core.config import Settings
from app.db.models import (
    AuditLog,
    FileTransferRecord,
    GuacamoleLaunchIntent,
    RemoteSession,
    TransferDirection,
    TransferStatus,
    User,
    WorkspaceCollaboration,
    WorkspaceLease,
    WorkspaceLeaseRenewal,
    WorkspaceLeaseStatus,
)
from app.db.types import UUIDBinary
from app.proxmox.provider import ProxmoxFailureReason
from app.workspaces.bindings import lease_binding_snapshots

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

EventCategory = Literal["LEASE", "RDP", "COLLABORATION", "FILE_TRANSFER"]
EventOutcome = Literal[
    "SUCCESS", "FAILURE", "DENIED", "CANCELLED", "PENDING", "RECORDED", "UNKNOWN"
]

_TERMINAL_LEASE_ACTION = {
    WorkspaceLeaseStatus.RELEASED: "LEASE_RELEASED",
    WorkspaceLeaseStatus.FORCE_RELEASED: "LEASE_FORCE_RELEASED",
    WorkspaceLeaseStatus.EXPIRED: "LEASE_EXPIRED",
}
_TERMINAL_AUDIT_ACTIONS = {*_TERMINAL_LEASE_ACTION.values(), "LEASE_NO_SESSION_RELEASED"}
_LEASE_AUDIT_ACTIONS = {
    "LEASE_RENEWED",
    "LEASE_RENEW_FAILED",
    "LEASE_RELEASE_REQUESTED",
    "LEASE_FORCE_RELEASE_REQUESTED",
    "LEASE_EXPIRY_RELEASE_REQUESTED",
    "LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED",
    "LEASE_RELEASE_RETRY_REQUESTED",
    "LEASE_RELEASE_FAILED",
    "LEASE_DISCONNECT_REQUESTED",
    "LEASE_DISCONNECT_FAILED",
    *_TERMINAL_AUDIT_ACTIONS,
}
_RDP_LEASE_AUDIT_ACTIONS = {
    "GUACAMOLE_LAUNCH_REJECTED",
    "GUACAMOLE_CONNECT_EVENT_REJECTED",
    "GUACAMOLE_DISCONNECT_EVENT_REJECTED",
}
_RDP_INTENT_AUDIT_ACTIONS = {
    "GUACAMOLE_LAUNCH_CREATED",
    "GUACAMOLE_LAUNCH_RETRIED",
    "GUACAMOLE_LAUNCH_FAILED",
    "GUACAMOLE_LAUNCH_EXPIRED",
}
_COLLABORATION_AUDIT_ACTIONS = {
    "COLLABORATION_ACCEPT",
    "COLLABORATION_GUEST_REMOVED",
    "COLLABORATION_GUEST_JOINED",
    "COLLABORATION_INVITATION_EXPIRED",
    "COLLABORATION_LEASE_EXPIRED",
    "COLLABORATION_LEASE_FORCE_RELEASED",
    "COLLABORATION_LEASE_RELEASE_REQUESTED",
    "COLLABORATION_ACCESS_REVOKED",
    "COLLABORATION_DECLINED",
    "COLLABORATION_OWNER_ABSENT",
    "COLLABORATION_GUEST_INVALIDATED",
    "COLLABORATION_LEAVE",
    "COLLABORATION_GRANT",
    "COLLABORATION_ENDED",
    "COLLABORATION_STOP_REQUESTED",
    "COLLABORATION_PREPARE_REJECTED",
    "COLLABORATION_CLOSE_WITNESSED",
    "COLLABORATION_CLOSE_RECHECK_REQUESTED",
    "COLLABORATION_CLOSED",
}
_PENDING_ACTIONS = {
    "LEASE_RELEASE_REQUESTED",
    "LEASE_FORCE_RELEASE_REQUESTED",
    "LEASE_EXPIRY_RELEASE_REQUESTED",
    "LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED",
    "LEASE_RELEASE_RETRY_REQUESTED",
    "LEASE_DISCONNECT_REQUESTED",
    "GUACAMOLE_LAUNCH_CREATED",
    "GUACAMOLE_LAUNCH_RETRIED",
    "COLLABORATION_ACCEPT",
    "COLLABORATION_GRANT",
    "COLLABORATION_ENDED",
    "COLLABORATION_STOP_REQUESTED",
    "COLLABORATION_CLOSE_RECHECK_REQUESTED",
}
_DENIED_ACTIONS = {*_RDP_LEASE_AUDIT_ACTIONS, "COLLABORATION_PREPARE_REJECTED"}
_SAFE_REASON_CODES = {
    *(reason.value for reason in ProxmoxFailureReason),
    "FILE_TRANSFER_PENDING",
    "FORCE_RELEASED",
    "GUACAMOLE_LAUNCH_EXPIRED",
    "GUACAMOLE_NOT_CONFIGURED",
    "GUACAMOLE_REVOKE_PENDING",
    "GUACAMOLE_REVOKE_RETRY_EXHAUSTED",
    "GUACAMOLE_REVOKE_RETRY_PENDING",
    "GUACAMOLE_SESSION_CONFLICT",
    "GUACAMOLE_UNAVAILABLE",
    "HOSPITAL_ACCESS_REVOKED",
    "hospital_access_revoked",
    "LEASE_DISCONNECT_WITNESS_REQUIRED",
    "LEASE_DURATION_INVALID",
    "LEASE_EXPIRED",
    "LEASE_FORBIDDEN",
    "LEASE_RELEASED",
    "LEASE_SESSIONS_ACTIVE",
    "LEASE_STATE_CONFLICT",
    "TUNNEL_CLOSED",
    "TUNNEL_DISCONNECTED",
    "TRANSFER_BLOCKED",
    "TRANSFER_CANCELLED",
    "TRANSFER_COMPLETED",
    "TRANSFER_EXPIRED",
    "TRANSFER_FAILED",
    "TRANSFER_FORCE_CANCELLED",
    "TRANSFER_RELEASE_TIMEOUT",
    "USER_DISCONNECT",
    "WORKSPACE_BUSY",
}


class TimelineHistoricalTargetResponse(ApiModel):
    proxmox_vm_id: int


class TimelineLeaseResponse(AdminWorkspaceLeaseResponse):
    @field_serializer("historical_binding", when_used="json")
    def _serialize_binding(
        self, binding: HistoricalTargetResponse | None
    ) -> TimelineHistoricalTargetResponse | None:
        if binding is None:
            return None
        return TimelineHistoricalTargetResponse(proxmox_vm_id=binding.proxmox_vm_id)


class AuditTimelineEventResponse(ApiModel):
    key: str
    category: EventCategory
    action: str
    outcome: EventOutcome
    occurred_at: datetime
    actor_name: str | None
    subject_name: str | None
    direction: TransferDirection | None
    byte_count: int | None
    reason_code: str | None


class AuditTimelineResponse(ApiModel):
    lease: TimelineLeaseResponse
    items: list[AuditTimelineEventResponse]
    offset: int
    limit: int
    total: int


def _safe_reason(value: str | None) -> str | None:
    return value if value in _SAFE_REASON_CODES else None


def _event(
    event_id: SQLColumnExpression[UUID],
    occurred_at: SQLColumnExpression[datetime | None],
    *,
    stream: str,
    category: EventCategory,
    action: str | SQLColumnExpression[str],
    outcome: str | SQLColumnExpression[str] = "SUCCESS",
    actor: SQLColumnExpression[UUID | None] | None = None,
    subject: SQLColumnExpression[UUID | None] | None = None,
    direction: SQLColumnExpression[TransferDirection] | None = None,
    byte_count: SQLColumnExpression[int] | None = None,
    reason: SQLColumnExpression[str | None] | None = None,
) -> Select[Any]:
    # All streams use the same columns, with no general-purpose audit metadata.
    return select(
        event_id.label("event_id"),
        occurred_at.label("occurred_at"),
        literal(stream).label("stream"),
        literal(category).label("category"),
        (literal(action) if isinstance(action, str) else action).label("action"),
        (literal(outcome) if isinstance(outcome, str) else outcome).label("outcome"),
        (literal(None, UUIDBinary()) if actor is None else actor).label("actor_id"),
        (literal(None, UUIDBinary()) if subject is None else subject).label("subject_id"),
        (literal(None) if direction is None else direction).label("direction"),
        (literal(None) if byte_count is None else byte_count).label("byte_count"),
        (literal(None) if reason is None else reason).label("reason_code"),
    ).where(occurred_at.is_not(None))


def _lease_events(lease: WorkspaceLease) -> list[Select[Any]]:
    events = [
        _event(
            WorkspaceLease.id,
            WorkspaceLease.started_at,
            stream="lease",
            category="LEASE",
            action="LEASE_ACQUIRED",
            actor=WorkspaceLease.user_id,
        ).where(WorkspaceLease.id == lease.id),
        _event(
            WorkspaceLeaseRenewal.id,
            WorkspaceLeaseRenewal.created_at,
            stream="renewal",
            category="LEASE",
            action="LEASE_RENEWED",
            actor=WorkspaceLease.user_id,
        )
        .join(WorkspaceLease, WorkspaceLease.id == WorkspaceLeaseRenewal.lease_id)
        .where(WorkspaceLeaseRenewal.lease_id == lease.id),
    ]
    if (terminal_action := _TERMINAL_LEASE_ACTION.get(lease.status)) and lease.released_at:
        actor = (
            select(AuditLog.actor_user_id)
            .where(
                AuditLog.object_type == "WORKSPACE_LEASE",
                AuditLog.object_id == lease.id,
                AuditLog.action.in_((terminal_action, "LEASE_NO_SESSION_RELEASED")),
                AuditLog.result == "SUCCESS",
            )
            .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        events.append(
            _event(
                WorkspaceLease.id,
                WorkspaceLease.released_at,
                stream="release",
                category="LEASE",
                action=terminal_action,
                actor=actor,
            ).where(WorkspaceLease.id == lease.id)
        )
    return events


def _rdp_events(lease_id: UUID) -> list[Select[Any]]:
    # A verified disconnect can insert a closure witness before any connect arrives.
    # Its equal timestamps establish closure only. A real legacy session has a live
    # observation or positive elapsed time, and a v1 session has a connect receipt.
    connected = or_(
        RemoteSession.connect_event_id.is_not(None),
        RemoteSession.disconnected_at.is_(None),
        RemoteSession.connected_at < RemoteSession.disconnected_at,
    )
    return [
        _event(
            RemoteSession.id,
            RemoteSession.connected_at,
            stream="connect",
            category="RDP",
            action="GUACAMOLE_SESSION_CONNECTED",
        ).where(RemoteSession.lease_id == lease_id, connected),
        _event(
            RemoteSession.id,
            RemoteSession.disconnected_at,
            stream="disconnect",
            category="RDP",
            action="GUACAMOLE_SESSION_DISCONNECTED",
            reason=RemoteSession.disconnect_reason,
        ).where(RemoteSession.lease_id == lease_id),
    ]


def _collaboration_scope(lease: WorkspaceLease) -> SQLColumnExpression[bool]:
    parent_session = exists().where(
        RemoteSession.id == WorkspaceCollaboration.remote_session_id,
        RemoteSession.lease_id == lease.id,
    )
    return and_(
        WorkspaceCollaboration.lease_id == lease.id,
        WorkspaceCollaboration.instance_id == lease.workspace_instance_id,
        parent_session,
    )


def _collaboration_events(lease: WorkspaceLease) -> list[Select[Any]]:
    scope = _collaboration_scope(lease)
    recorded_departure = exists().where(
        AuditLog.object_type == "WORKSPACE_COLLABORATION",
        AuditLog.object_id == WorkspaceCollaboration.id,
        AuditLog.action.in_(
            (
                "COLLABORATION_GUEST_REMOVED",
                "COLLABORATION_GUEST_INVALIDATED",
                "COLLABORATION_DECLINED",
                "COLLABORATION_LEAVE",
            )
        ),
        AuditLog.result == "SUCCESS",
    )
    return [
        _event(
            WorkspaceCollaboration.id,
            WorkspaceCollaboration.created_at,
            stream="invite",
            category="COLLABORATION",
            action="COLLABORATION_INVITED",
            outcome="RECORDED",
            actor=WorkspaceCollaboration.owner_user_id,
            subject=WorkspaceCollaboration.guest_user_id,
        ).where(scope),
        _event(
            WorkspaceCollaboration.id,
            WorkspaceCollaboration.activated_at,
            stream="join",
            category="COLLABORATION",
            action="COLLABORATION_ACTIVATED",
            subject=WorkspaceCollaboration.guest_user_id,
        ).where(scope),
        _event(
            WorkspaceCollaboration.id,
            WorkspaceCollaboration.guest_left_at,
            stream="leave",
            category="COLLABORATION",
            action="COLLABORATION_LEAVE",
            outcome="RECORDED",
            subject=WorkspaceCollaboration.guest_user_id,
        ).where(scope, ~recorded_departure),
    ]


def _transfer_events(lease_id: UUID) -> list[Select[Any]]:
    terminal_actions = {
        TransferStatus.COMPLETED: "FILE_TRANSFER_COMPLETED",
        TransferStatus.FAILED: "FILE_TRANSFER_FAILED",
        TransferStatus.CANCELLED: "FILE_TRANSFER_CANCELLED",
    }
    return [
        _event(
            FileTransferRecord.id,
            FileTransferRecord.started_at,
            stream="transfer-start",
            category="FILE_TRANSFER",
            action="FILE_TRANSFER_START",
            outcome="RECORDED",
            actor=FileTransferRecord.operator_id,
            direction=FileTransferRecord.direction,
        ).where(FileTransferRecord.lease_id == lease_id),
        _event(
            FileTransferRecord.id,
            FileTransferRecord.finished_at,
            stream="transfer-end",
            category="FILE_TRANSFER",
            actor=FileTransferRecord.operator_id,
            direction=FileTransferRecord.direction,
            byte_count=FileTransferRecord.byte_count,
            action=case(terminal_actions, value=FileTransferRecord.status),
            outcome=case(
                {
                    TransferStatus.COMPLETED: "RECORDED",
                    TransferStatus.FAILED: "FAILURE",
                    TransferStatus.CANCELLED: "CANCELLED",
                },
                value=FileTransferRecord.status,
            ),
            reason=FileTransferRecord.reason_code,
        ).where(
            FileTransferRecord.lease_id == lease_id,
            FileTransferRecord.status.in_(terminal_actions),
        ),
    ]


def _audit_event(category: EventCategory, **fields: Any) -> Select[Any]:
    return _event(
        AuditLog.id,
        AuditLog.occurred_at,
        stream="audit",
        category=category,
        action=AuditLog.action,
        outcome=AuditLog.result,
        actor=AuditLog.actor_user_id,
        reason=AuditLog.change_summary["error_code"].as_string(),
        **fields,
    ).select_from(AuditLog)


def _audit_events(lease: WorkspaceLease) -> list[Select[Any]]:
    lease_actions = _LEASE_AUDIT_ACTIONS
    if lease.released_at is not None and lease.status in _TERMINAL_LEASE_ACTION:
        # The persisted completion has the authoritative timestamp. Keep
        # requests and failures as separate events rather than manufacturing a duplicate.
        lease_actions = _LEASE_AUDIT_ACTIONS - _TERMINAL_AUDIT_ACTIONS
    renewal_exists = exists().where(
        WorkspaceLeaseRenewal.lease_id == lease.id,
        WorkspaceLeaseRenewal.idempotency_key_hash
        == AuditLog.change_summary["idempotency_key_hash"].as_string(),
    )
    return [
        _audit_event("LEASE").where(
            AuditLog.object_type == "WORKSPACE_LEASE",
            AuditLog.object_id == lease.id,
            AuditLog.action.in_(lease_actions),
            or_(AuditLog.action != "LEASE_RENEWED", ~renewal_exists),
        ),
        _audit_event("RDP").where(
            AuditLog.object_type == "WORKSPACE_LEASE",
            AuditLog.object_id == lease.id,
            AuditLog.action.in_(_RDP_LEASE_AUDIT_ACTIONS),
        ),
        _audit_event("RDP")
        .join(
            GuacamoleLaunchIntent,
            GuacamoleLaunchIntent.id == AuditLog.object_id,
        )
        .where(
            AuditLog.object_type == "GUACAMOLE_LAUNCH_INTENT",
            GuacamoleLaunchIntent.lease_id == lease.id,
            AuditLog.action.in_(_RDP_INTENT_AUDIT_ACTIONS),
        ),
        _audit_event("COLLABORATION", subject=WorkspaceCollaboration.guest_user_id)
        .join(
            WorkspaceCollaboration,
            WorkspaceCollaboration.id == AuditLog.object_id,
        )
        .where(
            AuditLog.object_type == "WORKSPACE_COLLABORATION",
            _collaboration_scope(lease),
            AuditLog.action.in_(_COLLABORATION_AUDIT_ACTIONS),
        ),
    ]


def _event_outcome(action: str, value: str) -> EventOutcome:
    if action in _DENIED_ACTIONS:
        return "DENIED"
    if action == "GUACAMOLE_LAUNCH_EXPIRED" or value == "FAILURE":
        return "FAILURE"
    if action in _PENDING_ACTIONS and value == "SUCCESS":
        return "PENDING"
    if value == "SUCCESS":
        return "SUCCESS"
    if value == "RECORDED":
        return "RECORDED"
    if value == "CANCELLED":
        return "CANCELLED"
    return "UNKNOWN"


def _timeline_lease(
    session: Session, settings: Settings, lease_id: UUID
) -> tuple[WorkspaceLease, TimelineLeaseResponse]:
    row = session.execute(_lease_select([WorkspaceLease.id == lease_id])).one_or_none()
    if row is None:
        raise AppError("LEASE_NOT_FOUND", "Lease not found", 404)
    (
        lease,
        instance,
        environment,
        hospital,
        user,
        slot,
        active_session,
        revoke_count,
        revoke_succeeded,
        revoke_failed,
        revoke_failure_code,
        revoke_error_code,
    ) = row
    delivery = _release_delivery(
        lease,
        settings,
        revoke_count=int(revoke_count or 0),
        revoke_succeeded=int(revoke_succeeded or 0),
        revoke_failed=int(revoke_failed or 0),
        revoke_failure_code=_safe_reason(revoke_failure_code),
        revoke_error_code=_safe_reason(revoke_error_code),
    )
    response = _lease_response(
        lease=lease,
        instance=instance,
        environment=environment,
        hospital=hospital,
        user=user,
        slot=slot,
        has_active_session=bool(active_session),
        settings=settings,
        historical_binding=lease_binding_snapshots(session, [lease]).get(lease.id),
        **delivery,
    )
    data = response.model_dump()
    if data["proxmox"] is not None:
        data["proxmox"]["error_code"] = _safe_reason(data["proxmox"]["error_code"])
    return lease, TimelineLeaseResponse.model_validate(data)


@router.get(
    "/workspace-leases/{lease_id}/audit-timeline",
    response_model=AuditTimelineResponse,
)
def get_audit_timeline(
    lease_id: UUID,
    session: DBSession,
    _admin: AdminUser,
    settings: SettingsDependency,
    response: Response,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
) -> AuditTimelineResponse:
    response.headers["Cache-Control"] = "no-store"
    lease, lease_response = _timeline_lease(session, settings, lease_id)
    events = union_all(
        *_lease_events(lease),
        *_rdp_events(lease.id),
        *_collaboration_events(lease),
        *_transfer_events(lease.id),
        *_audit_events(lease),
    ).subquery()
    total = int(session.scalar(select(func.count()).select_from(events)) or 0)
    rows = session.execute(
        select(events)
        .order_by(events.c.occurred_at.desc(), events.c.stream.desc(), events.c.event_id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    user_ids = {user_id for row in rows for user_id in (row.actor_id, row.subject_id) if user_id}
    names = dict(
        session.execute(select(User.id, User.name).where(User.id.in_(user_ids))).tuples().all()
    )
    items = [
        AuditTimelineEventResponse(
            key=str(uuid5(NAMESPACE_URL, f"remoteops:audit:{row.stream}:{row.event_id}")),
            category=row.category,
            action=row.action,
            outcome=_event_outcome(row.action, row.outcome),
            occurred_at=row.occurred_at,
            actor_name=names.get(row.actor_id),
            subject_name=names.get(row.subject_id),
            direction=row.direction,
            byte_count=(
                observed_bytes(
                    row.byte_count,
                    TransferStatus(row.action.removeprefix("FILE_TRANSFER_")),
                    row.reason_code,
                )
                if row.stream == "transfer-end" else row.byte_count
            ),
            reason_code=(
                safe_transfer_reason(row.reason_code)
                if row.stream == "transfer-end" else _safe_reason(row.reason_code)
            ),
        )
        for row in rows
    ]
    return AuditTimelineResponse(
        lease=lease_response,
        items=items,
        offset=offset,
        limit=limit,
        total=total,
    )
