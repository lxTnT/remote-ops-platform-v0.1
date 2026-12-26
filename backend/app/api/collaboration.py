"""Cookie-authenticated collaboration flow and Gateway-only evidence endpoints."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone
from itertools import islice
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app.api.auth import get_current_auth, get_invitation_auth
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import PrivateFilters, body_only
from app.api.workspaces import require_guacamole_control
from app.auth.hospital_access import hospital_access_enforced, hospital_scope_filter
from app.collaboration import service
from app.collaboration.gateway import CollaborationGateway, Command, Member, Snapshot
from app.core.config import get_settings
from app.db.models import (
    AuthSession,
    CollaborationOperation,
    Hospital,
    RemoteEnvironment,
    User,
    UserRole,
    WorkspaceCollaboration,
    WorkspaceLease,
    utcnow,
)

router = APIRouter(prefix="/api/v1", tags=["workspace-collaboration"])
DBSession = Annotated[Session, Depends(get_db)]
OperationKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
OVERVIEW_LIMIT = 20


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecipientRequest(Body):
    code: str = Field(min_length=10, max_length=10)


class InviteRequest(Body):
    confirmation_id: UUID | None = None
    recipient_user_id: UUID | None = None

    @model_validator(mode="after")
    def one_recipient(self) -> InviteRequest:
        if len(self.model_fields_set) != 1 or (
            (self.confirmation_id is None) == (self.recipient_user_id is None)
        ):
            raise ValueError("select exactly one recipient")
        return self


class ConnectionRequest(Body):
    expected_epoch: int = Field(ge=0)


class ControlRequest(ConnectionRequest):
    target: Member


class EndRequest(Body):
    release: bool = False


class AuthorizationRequest(Body):
    collaboration_id: UUID
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)


class OwnerTimeoutRequest(AuthorizationRequest):
    original_tunnel_id: UUID
    runtime_generation: UUID
    epoch: int = Field(ge=1)


class ClosureRequest(AuthorizationRequest):
    original_tunnel_id: UUID
    stop_generation: UUID
    operation_id: UUID
    runtime_generation: UUID
    witness_id: UUID


class CapabilityResponse(Body):
    connect: bool
    transfer: bool
    reclaim: bool
    leave: bool
    end: bool


class CollaborationResponse(Body):
    id: UUID
    lease_id: UUID
    role: Member
    state: Literal["invited", "preparing", "active", "switching", "stopping", "closed", "unknown"]
    invitation_expires_at: datetime | None = None
    input_mode: Literal["shared"] = "shared"
    epoch: int
    writer: Member | None
    owner_display_name: str
    guest_display_name: str
    capabilities: CapabilityResponse
    presence: Literal["owner", "both", "away", "left"] | None = None
    owner_remaining_ms: int | None = Field(default=None, ge=0, le=120000)


class OperationResponse(Body):
    operation_id: UUID
    collaboration: CollaborationResponse
    handoff_path: Literal["/guacamole/"] | None = None


class PairingResponse(Body):
    code: str
    expires_at: datetime


class RecipientResponse(Body):
    confirmation_id: UUID
    display_name: str
    expires_at: datetime


class RecipientChoice(Body):
    user_id: UUID
    display_name: str
    account_hint: str


class RecipientSearchResponse(Body):
    recipients: list[RecipientChoice]


class InvitationResponse(Body):
    id: UUID
    lease_id: UUID
    owner_display_name: str
    hospital_name: str
    environment_name: str
    expires_at: datetime


class OverviewResponse(Body):
    enabled: bool
    invitations: list[InvitationResponse] = Field(default_factory=list)
    collaborations: list[CollaborationResponse] = Field(default_factory=list)


class PendingCountResponse(Body):
    pending_count: int = Field(ge=0)


def _operator(request: Request, session: DBSession) -> tuple[AuthSession, User]:
    token, user = get_current_auth(request, session)
    if user.role != UserRole.OPERATOR:
        raise service.reject("OPERATOR_REQUIRED", "An operator account is required", 403)
    return token, user


Operator = Annotated[tuple[AuthSession, User], Depends(_operator)]


def _participant(request: Request, session: DBSession) -> tuple[AuthSession, User]:
    token, user = get_invitation_auth(request, session)
    if user.role != UserRole.OPERATOR:
        raise service.reject("OPERATOR_REQUIRED", "An operator account is required", 403)
    return token, user


Participant = Annotated[tuple[AuthSession, User], Depends(_participant)]


def _gateway() -> CollaborationGateway:
    return CollaborationGateway(get_settings())


Gateway = Annotated[CollaborationGateway, Depends(_gateway)]


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _operation_response(
    session: Session,
    row: WorkspaceCollaboration,
    op: CollaborationOperation,
    user_id: UUID,
    *,
    handed_off: bool = False,
    confirmed: bool = True,
) -> OperationResponse:
    return OperationResponse(
        operation_id=op.id,
        collaboration=CollaborationResponse.model_validate(
            service.view(session, row, user_id, confirmed=confirmed)
        ),
        handoff_path="/guacamole/" if handed_off else None,
    )


@router.post("/collaboration/pairing-codes")
def pairing_code(response: Response, session: DBSession, actor: Participant) -> PairingResponse:
    _private(response)
    token, user = actor
    code, expires = service.issue_pairing(session, token, user.id)
    return PairingResponse(code=code, expires_at=expires.replace(tzinfo=timezone.utc))


@router.post("/leases/{lease_id}/collaboration/recipient-confirmations")
def recipient_confirmation(
    lease_id: UUID,
    payload: RecipientRequest,
    response: Response,
    session: DBSession,
    actor: Operator,
) -> RecipientResponse:
    _private(response)
    token, user = actor
    confirmation, guest = service.confirm_recipient(session, lease_id, token, user.id, payload.code)
    return RecipientResponse(
        confirmation_id=confirmation.id,
        display_name=guest.name,
        expires_at=confirmation.expires_at.replace(tzinfo=timezone.utc),
    )


@router.post("/leases/{lease_id}/collaboration/invitations")
def invitation(
    lease_id: UUID,
    payload: InviteRequest,
    response: Response,
    session: DBSession,
    actor: Operator,
    key: OperationKey,
) -> OperationResponse:
    _private(response)
    token, user = actor
    row, op = service.invite(
        session,
        lease_id,
        token,
        user.id,
        key,
        payload.confirmation_id,
        recipient_user_id=payload.recipient_user_id,
    )
    return _operation_response(session, row, op, user.id)


class RecipientSearch(PrivateFilters):
    q: str = Field(min_length=2, max_length=80)


@router.post("/leases/{lease_id}/collaboration/recipients/search", dependencies=[Depends(body_only)])
def search_recipients(
    lease_id: UUID, filters: RecipientSearch, response: Response, session: DBSession, actor: Operator
) -> RecipientSearchResponse:
    return recipient_search(lease_id, filters.q, response, session, actor)


@router.get("/leases/{lease_id}/collaboration/recipients")
def recipient_search(
    lease_id: UUID,
    q: Annotated[str, Query(min_length=2, max_length=80)],
    response: Response,
    session: DBSession,
    actor: Operator,
) -> RecipientSearchResponse:
    _private(response)
    _token, user = actor
    return RecipientSearchResponse(
        recipients=[
            RecipientChoice.model_validate(choice)
            for choice in service.search_recipients(session, lease_id, user.id, q)
        ],
    )


def _owner_scope() -> ColumnElement[bool]:
    return (WorkspaceCollaboration.owner_user_id == WorkspaceLease.user_id) & hospital_scope_filter(
        WorkspaceCollaboration.owner_user_id,
        RemoteEnvironment.hospital_id,
        at=utcnow(),
        for_lease=True,
    )


def _observe(
    session: Session,
    gateway: CollaborationGateway,
    row: WorkspaceCollaboration,
    payload: Command,
) -> tuple[WorkspaceCollaboration, Snapshot | None]:
    observed_operation_id = row.last_operation_id
    row_id = row.id
    session.commit()  # The Gateway independently requests app-side authorization.
    if payload.kind == "inspect" and hospital_access_enforced():
        visible = session.scalar(
            select(WorkspaceCollaboration.id)
            .join(WorkspaceLease, WorkspaceLease.id == WorkspaceCollaboration.lease_id)
            .join(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
            .where(WorkspaceCollaboration.id == row_id, _owner_scope())
        )
        session.commit()
        if visible is None:
            return row, None
    try:
        snapshot = gateway.operation(payload)
    except AppError as error:
        if payload.kind == "prepare" and error.code == "COLLABORATION_ORIGINAL_NOT_OPEN":
            service.reject_unstarted_preparation(session, payload)
        if error.status_code == 409 and payload.kind != "inspect":
            session.rollback()
            raise
        snapshot = None
    if snapshot is None:
        session.rollback()
        refreshed = session.get(WorkspaceCollaboration, row_id)
        assert refreshed is not None
        # Do not extrapolate the last writer when the transport read is stale.
        return refreshed, None
    if (
        snapshot.state == "closed"
        and payload.kind == "inspect"
        and (
            snapshot.witness_id
            and snapshot.runtime_generation
            and snapshot.stop_generation
            and snapshot.stop_operation_id
        )
    ):
        service.closure_seen(
            session,
            collaboration_id=row_id,
            lease_id=payload.lease_id,
            launch_reference=payload.launch_reference,
            original_tunnel_id=payload.original_tunnel_id,
            stop_generation=snapshot.stop_generation,
            operation_id=snapshot.stop_operation_id,
            runtime_generation=snapshot.runtime_generation,
            witness_id=snapshot.witness_id,
        )
    return service.apply_snapshot(
        session,
        row_id,
        snapshot,
        observed_operation_id=observed_operation_id,
    ), snapshot


def _member_action(
    collaboration_id: UUID,
    *,
    kind: str,
    session: Session,
    response: Response,
    actor: tuple[AuthSession, User],
    gateway: CollaborationGateway,
    key: str,
    **parameters: Any,
) -> OperationResponse:
    _private(response)
    token, user = actor
    row, op, payload = service.prepare_action(
        session,
        collaboration_id,
        token,
        user.id,
        key,
        kind,
        **parameters,
    )
    member: Member = "owner" if row.owner_user_id == user.id else "guest"
    confirmed = True
    if payload is not None:
        row, snapshot = _observe(session, gateway, row, payload)
        confirmed = snapshot is not None
    elif row.state not in {"invited", "closed"}:
        # An idempotent replay only reads the original operation's transport state.
        row, snapshot = _observe(
            session,
            gateway,
            row,
            service.command(row, "inspect", operation_id=op.id, actor=member),
        )
        confirmed = snapshot is not None
    return _operation_response(session, row, op, user.id, confirmed=confirmed)


@router.post("/collaboration/invitations/{invitation_id}/accept")
def accept_invitation(
    invitation_id: UUID,
    response: Response,
    session: DBSession,
    actor: Participant,
    gateway: Gateway,
    key: OperationKey,
) -> OperationResponse:
    return _member_action(
        invitation_id,
        kind="accept",
        session=session,
        response=response,
        actor=actor,
        gateway=gateway,
        key=key,
    )


@router.post("/collaboration/invitations/{invitation_id}/decline")
def decline_invitation(
    invitation_id: UUID,
    response: Response,
    session: DBSession,
    actor: Participant,
    key: OperationKey,
) -> dict[str, bool]:
    _private(response)
    token, user = actor
    service.decline_invitation(session, invitation_id, token, user.id, key)
    return {"declined": True}


def _received_invitations(
    session: Session, user_id: UUID
) -> Iterator[tuple[WorkspaceCollaboration, str, str, str]]:
    rows = (
        session.execute(
            select(
                WorkspaceCollaboration,
                WorkspaceLease,
                User.name,
                Hospital.name,
                RemoteEnvironment.name,
            )
            .join(WorkspaceLease, WorkspaceLease.id == WorkspaceCollaboration.lease_id)
            .join(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
            .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
            .join(User, User.id == WorkspaceCollaboration.owner_user_id)
            .where(
                WorkspaceCollaboration.guest_user_id == user_id,
                WorkspaceCollaboration.state == "invited",
                WorkspaceCollaboration.active_parent_id.is_not(None),
                WorkspaceCollaboration.invitation_expires_at > utcnow(),
                _owner_scope(),
            )
            .order_by(WorkspaceCollaboration.created_at.desc(), WorkspaceCollaboration.id.desc())
        )
        .tuples()
        .all()
    )
    for row, lease, owner_name, hospital_name, environment_name in rows:
        if service.collaboration_available_for_invite(session, lease, row):
            yield row, owner_name, hospital_name, environment_name


@router.get("/me/collaborations/pending-count")
def pending_collaboration_count(
    response: Response, session: DBSession, actor: Participant
) -> PendingCountResponse:
    _private(response)
    _, user = actor
    with session.no_autoflush:
        count = sum(1 for _ in _received_invitations(session, user.id)) if service.enabled() else 0
    return PendingCountResponse(pending_count=count)


@router.get("/me/collaborations")
def my_collaborations(
    response: Response,
    session: DBSession,
    actor: Participant,
    gateway: Gateway,
) -> OverviewResponse:
    _private(response)
    token, user = actor
    result = OverviewResponse(enabled=service.enabled())
    if result.enabled:
        result.invitations = [
            InvitationResponse(
                id=row.id,
                lease_id=row.lease_id,
                owner_display_name=owner_name,
                hospital_name=hospital_name,
                environment_name=environment_name,
                expires_at=row.invitation_expires_at.replace(tzinfo=timezone.utc),
            )
            for row, owner_name, hospital_name, environment_name in islice(
                _received_invitations(session, user.id), OVERVIEW_LIMIT
            )
        ]
    rows = session.scalars(
        select(WorkspaceCollaboration)
        .join(WorkspaceLease, WorkspaceLease.id == WorkspaceCollaboration.lease_id)
        .join(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
        .where(
            WorkspaceCollaboration.active_parent_id.is_not(None),
            _owner_scope(),
            or_(
                (WorkspaceCollaboration.owner_auth_session_id == token.id)
                & (WorkspaceCollaboration.owner_user_id == user.id),
                (WorkspaceCollaboration.guest_user_id == user.id)
                & (WorkspaceCollaboration.guest_auth_session_id == token.id)
                & (WorkspaceCollaboration.state != "invited"),
            ),
        )
        .order_by(WorkspaceCollaboration.created_at.desc())
        .limit(OVERVIEW_LIMIT)
    ).all()
    for row in rows:
        confirmed = True
        snapshot = None
        member: Member = "owner" if row.owner_user_id == user.id else "guest"
        if row.state == "invited":
            if member == "guest" or row.invitation_expires_at <= utcnow() or not result.enabled:
                continue
        elif row.guest_left_at is not None and member == "guest":
            continue
        elif row.last_operation_id or row.stop_operation_id:
            query_id = row.stop_operation_id if row.state == "stopping" else row.last_operation_id
            if query_id is not None:
                row, snapshot = _observe(
                    session,
                    gateway,
                    row,
                    service.command(row, "inspect", operation_id=query_id, actor=member),
                )
                confirmed = snapshot is not None
        if row.state != "closed":
            view = CollaborationResponse.model_validate(
                service.view(session, row, user.id, confirmed=confirmed)
            )
            if row.guest_left_at is not None and member == "owner":
                view.presence = "left"
            elif snapshot and snapshot.epoch == row.epoch and row.state == "active":
                view.presence = snapshot.presence
                view.owner_remaining_ms = snapshot.owner_remaining_ms
            result.collaborations.append(view)
    return result


class DesktopPresence(Body):
    state: Literal["none", "unknown", "owner", "both", "away", "left", "ending"]
    peer: str | None = None
    owner_remaining_ms: int | None = None


@router.get("/leases/{lease_id}/collaboration/presence", response_model=DesktopPresence)
def desktop_presence(
    lease_id: UUID,
    session: DBSession,
    actor: Participant,
    gateway: Gateway,
    response: Response,
    collaboration_id: UUID | None = None,
) -> DesktopPresence:
    _private(response)
    token, user = actor
    member: Member = "guest" if collaboration_id else "owner"
    binding = (
        (
            WorkspaceCollaboration.id == collaboration_id,
            WorkspaceCollaboration.guest_user_id == user.id,
            WorkspaceCollaboration.guest_auth_session_id == token.id,
        )
        if collaboration_id else (
            WorkspaceCollaboration.owner_user_id == user.id,
            WorkspaceCollaboration.owner_auth_session_id == token.id,
        )
    )
    query = (
        select(WorkspaceCollaboration)
        .join(WorkspaceLease, WorkspaceLease.id == WorkspaceCollaboration.lease_id)
        .join(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
        .where(
            WorkspaceCollaboration.lease_id == lease_id,
            WorkspaceCollaboration.active_parent_id.is_not(None),
            WorkspaceCollaboration.state != "invited",
            _owner_scope(),
            *binding,
        )
        .execution_options(populate_existing=True)
    )
    row = session.scalar(query)
    if row is None or (member == "guest" and row.guest_left_at):
        return DesktopPresence(state="none")
    if row.state == "stopping":
        return DesktopPresence(state="ending")
    if row.guest_left_at:
        return DesktopPresence(state="left")
    if row.last_operation_id is None or row.state != "active":
        return DesktopPresence(state="unknown")
    command = service.command(row, "inspect", operation_id=row.last_operation_id, actor=member)
    session.rollback()
    try:
        snapshot = gateway.operation(command)
    except AppError:
        return DesktopPresence(state="unknown")
    row = session.scalar(query)
    if (
        row is None or row.id != command.collaboration_id
        or row.guest_left_at is not None or row.state != "active"
        or row.epoch != snapshot.epoch or snapshot.state != "active"
        or snapshot.revision < row.gateway_revision or not snapshot.presence
    ):
        return DesktopPresence(state="unknown")
    lease = session.get(WorkspaceLease, lease_id)
    if lease is None or not all(service.authorization(session, row, lease)):
        return DesktopPresence(state="unknown")
    peer_id = row.guest_user_id if member == "owner" else row.owner_user_id
    return DesktopPresence(
        state=snapshot.presence,
        peer=session.scalar(select(User.name).where(User.id == peer_id)),
        owner_remaining_ms=snapshot.owner_remaining_ms,
    )


@router.post("/collaborations/{collaboration_id}/connections")
def collaboration_connection(
    collaboration_id: UUID,
    payload: ConnectionRequest,
    request: Request,
    response: Response,
    session: DBSession,
    actor: Participant,
    gateway: Gateway,
    key: OperationKey,
) -> OperationResponse:
    _private(response)
    token, user = actor
    user_id = user.id
    row, op, transport = service.prepare_action(
        session,
        collaboration_id,
        token,
        user_id,
        key,
        "grant",
        expected_epoch=payload.expected_epoch,
    )
    if transport is None:
        # An old response can be read back but cannot refresh a browser
        # credential or mint another one-shot transport reservation.
        return _operation_response(session, row, op, user_id)
    row, snapshot = _observe(session, gateway, row, transport)
    if (
        snapshot is None
        or snapshot.grant_reference is None
        or snapshot.epoch != payload.expected_epoch
    ):
        return _operation_response(session, row, op, user_id, confirmed=snapshot is not None)
    lease, row, member = service.lock_for_member(
        session, collaboration_id, token, user_id, require_scope=True
    )
    owner_ms, guest_ms = service.authorization(session, row, lease, scope_locked=True)
    if not owner_ms or (member == "guest" and not guest_ms) or row.epoch != payload.expected_epoch:
        raise service.reject("CONTROL_CONFLICT", "Collaboration permission has changed")
    settings = get_settings()
    session.commit()
    handoff = gateway.browser_handoff(
        snapshot.grant_reference,
        request.cookies.get(settings.collaboration_browser_cookie_name),
    )
    lease, row, member = service.lock_for_member(
        session, collaboration_id, token, user_id, require_scope=True
    )
    owner_ms, guest_ms = service.authorization(session, row, lease, scope_locked=True)
    if not owner_ms or (member == "guest" and not guest_ms) or row.epoch != payload.expected_epoch:
        raise service.reject("CONTROL_CONFLICT", "Collaboration permission has changed")
    for name, value in (
        (settings.collaboration_browser_cookie_name, handoff.browser_session),
        (settings.collaboration_ticket_cookie_name, handoff.browser_ticket),
    ):
        response.set_cookie(
            name,
            value,
            max_age=handoff.max_age_seconds,
            httponly=True,
            secure=True,
            samesite="strict",
        )
    return _operation_response(session, row, op, user_id, handed_off=True)


@router.post("/collaborations/{collaboration_id}/control")
def change_control(
    collaboration_id: UUID,
    payload: ControlRequest,
    response: Response,
    session: DBSession,
    actor: Operator,
    gateway: Gateway,
    key: OperationKey,
) -> OperationResponse:
    return _member_action(
        collaboration_id,
        kind="control",
        session=session,
        response=response,
        actor=actor,
        gateway=gateway,
        key=key,
        target=payload.target,
        expected_epoch=payload.expected_epoch,
    )


@router.post("/collaborations/{collaboration_id}/leave")
def leave(
    collaboration_id: UUID,
    response: Response,
    session: DBSession,
    actor: Participant,
    gateway: Gateway,
    key: OperationKey,
) -> OperationResponse:
    return _member_action(
        collaboration_id,
        kind="leave",
        session=session,
        response=response,
        actor=actor,
        gateway=gateway,
        key=key,
    )


@router.post("/collaborations/{collaboration_id}/end")
def end(
    collaboration_id: UUID,
    payload: EndRequest,
    response: Response,
    session: DBSession,
    actor: Operator,
    gateway: Gateway,
    key: OperationKey,
) -> OperationResponse:
    return _member_action(
        collaboration_id,
        kind="end",
        session=session,
        response=response,
        actor=actor,
        gateway=gateway,
        key=key,
        release=payload.release,
    )


@router.post(
    "/guacamole/collaboration/authorization",
    dependencies=[Depends(require_guacamole_control)],
)
def gateway_authorization(
    payload: AuthorizationRequest,
    response: Response,
    session: DBSession,
) -> dict[str, bool | int]:
    _private(response)
    row = session.get(WorkspaceCollaboration, payload.collaboration_id)
    lease = session.get(WorkspaceLease, payload.lease_id)
    owner = guest = 0
    if (
        row is not None
        and lease is not None
        and row.lease_id == lease.id
        and (row.launch_reference == payload.launch_reference)
    ):
        owner, guest = service.authorization(session, row, lease)
        if not owner and row.state in {"preparing", "active", "switching", "unknown"}:
            service.reconcile_owner_revocation(session, row)
    return {
        "owner_valid": owner > 0,
        "guest_valid": guest > 0,
        "owner_max_age_ms": min(10000, owner),
        "guest_max_age_ms": min(10000, guest),
    }


@router.post(
    "/guacamole/collaboration/owner-timeout",
    dependencies=[Depends(require_guacamole_control)],
)
def owner_timeout(
    payload: OwnerTimeoutRequest, response: Response, session: DBSession, gateway: Gateway
) -> dict[str, bool]:
    _private(response)
    service.confirm_owner_timeout(session, gateway, **payload.model_dump())
    return {"acknowledged": True}


@router.post(
    "/guacamole/collaboration/closed",
    dependencies=[Depends(require_guacamole_control)],
)
def gateway_closed(
    payload: ClosureRequest,
    response: Response,
    session: DBSession,
) -> dict[str, bool]:
    _private(response)
    service.closure_seen(
        session,
        **payload.model_dump(exclude={"original_tunnel_id"}),
        original_tunnel_id=str(payload.original_tunnel_id),
    )
    return {"acknowledged": True}
