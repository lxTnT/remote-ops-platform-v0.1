"""Administrator view of collaboration invitations and their recorded outcomes."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import ConfigDict, Field
from sqlalchemy import and_, case, exists, func, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

from app.api import lease_search
from app.api.admin_workspaces import _utc_query_time
from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import SearchName, SearchPage, body_only
from app.api.schema import ApiModel
from app.api.workspaces import require_guacamole_control
from app.db.models import (
    AuditLog,
    Hospital,
    RemoteEnvironment,
    RemoteSession,
    User,
    WorkspaceCollaboration,
    WorkspaceLease,
    utcnow,
)
from app.workspaces.bindings import lease_binding_snapshots

router = APIRouter(prefix="/api/v1", tags=["collaboration-audit"])
Status = Literal[
    "invited", "expired", "declined", "preparing", "active", "switching",
    "left", "stopping", "closed", "unknown",
]
SearchText = Annotated[str | None, Query(max_length=255)]
_OUTCOMES = {
    "DECLINED": "declined",
    "PREPARE_REJECTED": "prepare_rejected",
    "GUEST_REMOVED": "guest_removed",
    "GUEST_INVALIDATED": "guest_invalidated",
    "LEAVE": "guest_left",
    "OWNER_ABSENT": "owner_absent",
    "ENDED": "owner_ended",
    "INVITATION_EXPIRED": "invitation_expired",
    "LEASE_EXPIRED": "lease_expired",
    "ACCESS_REVOKED": "access_revoked",
    "LEASE_FORCE_RELEASED": "forced_release",
    "LEASE_RELEASE_REQUESTED": "lease_release",
}


class CollaborationAuditItem(ApiModel):
    id: UUID
    lease_id: UUID
    owner_name: str | None
    guest_name: str | None
    hospital_name: str | None
    environment_name: str | None
    vm_id: int | None
    vm_name: str | None
    invited_at: datetime
    accepted_at: datetime | None
    activated_at: datetime | None
    joined_at: datetime | None
    ended_at: datetime | None
    status: Status
    reason: str | None


class CollaborationAuditPage(ApiModel):
    items: list[CollaborationAuditItem]
    total: int
    offset: int
    limit: int


def _event_times(session: Session, ids: list[UUID]) -> dict[UUID, dict[str, datetime]]:
    if not ids:
        return {}
    actions = {*_OUTCOMES, "ACCEPT", "GUEST_JOINED", "CLOSED"}
    statement = (
        select(AuditLog.object_id, AuditLog.action, func.min(AuditLog.occurred_at))
        .where(
            AuditLog.object_type == "WORKSPACE_COLLABORATION",
            AuditLog.object_id.in_(ids),
            AuditLog.result == "SUCCESS",
            AuditLog.action.in_({"COLLABORATION_" + action for action in actions}),
        )
        .group_by(AuditLog.object_id, AuditLog.action)
    )
    events: dict[UUID, dict[str, datetime]] = {}
    for record_id, action, occurred_at in session.execute(statement):
        events.setdefault(record_id, {})[action.removeprefix("COLLABORATION_")] = occurred_at
    return events


def _status(now: datetime):
    collab = WorkspaceCollaboration

    def recorded(action: str):
        return exists().where(
            AuditLog.object_type == "WORKSPACE_COLLABORATION",
            AuditLog.object_id == collab.id,
            AuditLog.action == action,
            AuditLog.result == "SUCCESS",
        )

    return case(
        ((collab.state == "closed") & recorded("COLLABORATION_DECLINED"), "declined"),
        ((collab.state == "closed") & recorded("COLLABORATION_INVITATION_EXPIRED"), "expired"),
        ((collab.state == "invited") & (collab.invitation_expires_at <= now), "expired"),
        (collab.guest_left_at.is_not(None), "left"),
        (
            collab.state.in_(("invited", "preparing", "active", "switching", "stopping", "closed")),
            collab.state,
        ),
        else_="unknown",
    )


class GuestJoined(ApiModel):
    model_config = ConfigDict(extra="forbid")
    collaboration_id: UUID
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    original_tunnel_id: UUID
    epoch: int = Field(strict=True, ge=1)


@router.post(
    "/guacamole/collaboration/guest-joined",
    dependencies=[Depends(require_guacamole_control)],
)
def record_guest_joined(
    payload: GuestJoined, session: Annotated[Session, Depends(get_db)], response: Response
) -> dict[str, bool]:
    response.headers["Cache-Control"] = "no-store"
    collab = WorkspaceCollaboration
    record = session.scalar(
        select(collab)
        .where(
            collab.id == payload.collaboration_id,
            collab.lease_id == payload.lease_id,
            collab.launch_reference == payload.launch_reference,
            collab.original_tunnel_id == str(payload.original_tunnel_id),
            collab.active_parent_id == collab.remote_session_id,
            collab.guest_auth_session_id.is_not(None),
            collab.guest_left_at.is_(None),
            collab.state == "active",
            collab.epoch == payload.epoch,
        )
        .with_for_update()
    )
    if record is None:
        raise AppError("COLLABORATION_NOT_ACTIVE", "Guest connection no longer current", 409)
    found = session.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.object_type == "WORKSPACE_COLLABORATION",
            AuditLog.object_id == record.id,
            AuditLog.action == "COLLABORATION_GUEST_JOINED",
            AuditLog.result == "SUCCESS",
        )
        .limit(1)
        .with_for_update()
    )
    if not found:
        session.add(AuditLog(
            actor_user_id=record.guest_user_id,
            object_type="WORKSPACE_COLLABORATION",
            object_id=record.id,
            action="COLLABORATION_GUEST_JOINED",
            result="SUCCESS",
        ))
    session.commit()
    return {"acknowledged": True}


class CollaborationSearch(SearchPage):
    owner: SearchName | None = None
    guest: SearchName | None = None
    hospital_name: SearchName | None = None
    environment_name: SearchName | None = None
    asset: SearchName | None = None
    invited_from: datetime | None = None
    invited_to: datetime | None = None
    status: Status | None = None


@router.post("/admin/collaboration-audit/search", dependencies=[Depends(body_only)])
def search_collaborations(
    session: Annotated[Session, Depends(get_db)], admin: Annotated[User, Depends(require_admin)],
    response: Response, filters: CollaborationSearch,
) -> CollaborationAuditPage:
    return list_collaboration_audit(session, admin, response, **filters.model_dump())


@router.get("/admin/collaboration-audit", response_model=CollaborationAuditPage)
def list_collaboration_audit(
    session: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    response: Response,
    owner: SearchText = None,
    guest: SearchText = None,
    hospital_name: SearchText = None,
    environment_name: SearchText = None,
    asset: SearchText = None,
    invited_from: datetime | None = None,
    invited_to: datetime | None = None,
    status: Status | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=100),
) -> CollaborationAuditPage:
    response.headers["Cache-Control"] = "no-store"
    try:
        start = _utc_query_time(invited_from) if invited_from else None
        end = _utc_query_time(invited_to) if invited_to else None
    except OverflowError:
        raise AppError("VALIDATION_ERROR", "Invalid invitation period", 422) from None
    if start and end and start >= end:
        raise AppError("VALIDATION_ERROR", "Invalid invitation period", 422)

    collab = WorkspaceCollaboration
    lease = WorkspaceLease
    owner_user, guest_user = aliased(User), aliased(User)
    state = _status(utcnow())
    statement = (
        select(
            collab, lease, owner_user.name, guest_user.name, Hospital.name, RemoteEnvironment.name,
            state.label("audit_status"),
        )
        .select_from(collab)
        .join(lease, and_(
            lease.id == collab.lease_id,
            lease.user_id == collab.owner_user_id,
            lease.workspace_instance_id == collab.instance_id,
        ))
        .join(RemoteSession, and_(
            RemoteSession.id == collab.remote_session_id,
            RemoteSession.lease_id == lease.id,
        ))
        .outerjoin(owner_user, owner_user.id == collab.owner_user_id)
        .outerjoin(guest_user, guest_user.id == collab.guest_user_id)
        .outerjoin(RemoteEnvironment, RemoteEnvironment.id == lease.remote_environment_id)
        .outerjoin(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
    )
    for column, phrase in ((collab.owner_user_id, owner), (collab.guest_user_id, guest)):
        if text := (phrase or "").strip():
            statement = statement.where(
                column.in_(select(User.id).where(lease_search.user_match(text)))
            )
    if text := (hospital_name or "").strip():
        statement = statement.where(lease_search.hospital_match(text))
    if text := (environment_name or "").strip():
        statement = statement.where(RemoteEnvironment.name.icontains(text, autoescape=True))
    if start:
        statement = statement.where(collab.created_at >= start)
    if end:
        statement = statement.where(collab.created_at < end)
    if status:
        statement = statement.where(state == status)
    if text := (asset or "").strip():
        number = lease_search.vm_number(text)
        if number is None:
            statement = statement.where(
                lease.allocated_proxmox_vm_id.is_not(None),
                lease.allocated_vm_name.icontains(text, autoescape=True),
            )
        else:
            matching_leases = statement.with_only_columns(lease.id)
            history = lease_search.legacy_vms(session, [lease.id.in_(matching_leases)], ())
            keys = [key for key, vm_id in history.items() if vm_id == number]
            match = lease.allocated_proxmox_vm_id == number
            if keys:
                match = or_(match, and_(
                    lease.allocated_proxmox_vm_id.is_(None),
                    tuple_(
                        lease.workspace_instance_id, lease.remote_environment_id,
                        lease.release_binding_fingerprint,
                    ).in_(keys),
                ))
            statement = statement.where(match)

    total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = session.execute(
        statement.order_by(collab.created_at.desc(), collab.id.desc()).offset(offset).limit(limit)
    ).all()
    history_by_lease = lease_binding_snapshots(
        session, [row[1] for row in rows if row[1].allocated_proxmox_vm_id is None]
    )
    events = _event_times(session, [row[0].id for row in rows])
    items = []
    for record, allocation, owner_name, guest_name, hospital, environment, value in rows:
        times = events.get(record.id, {})
        ended_at = record.guest_left_at
        if value in {"closed", "declined"}:
            ended_at = times.get("CLOSED") or times.get("DECLINED") or times.get("PREPARE_REJECTED")
            if not ended_at and record.guest_auth_session_id is None:
                ended_at = next((times[key] for key in _OUTCOMES if key in times), None)
        if value == "expired":
            ended_at = record.invitation_expires_at
        reason = next((_OUTCOMES[action] for action in _OUTCOMES if action in times), None)
        vm_id = allocation.allocated_proxmox_vm_id
        items.append(CollaborationAuditItem(
            id=record.id, lease_id=allocation.id, owner_name=owner_name, guest_name=guest_name,
            hospital_name=hospital, environment_name=environment,
            vm_id=vm_id if vm_id is not None else history_by_lease.get(allocation.id, {}).get(
                "proxmox_vm_id"
            ),
            vm_name=allocation.allocated_vm_name if vm_id is not None else None,
            invited_at=record.created_at, accepted_at=times.get("ACCEPT"),
            activated_at=record.activated_at, joined_at=times.get("GUEST_JOINED"),
            ended_at=ended_at, status=value,
            reason="invitation_expired" if value == "expired" else reason,
        ))
    return CollaborationAuditPage(items=items, total=total, offset=offset, limit=limit)
