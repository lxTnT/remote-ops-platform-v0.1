"""Uncached permission check for an exact Gateway launch."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_db
from app.api.schema import ApiModel
from app.api.workspaces import require_guacamole_control
from app.auth.hospital_access import hospital_access_enforced, hospital_scope_filter
from app.db.models import (
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    RemoteEnvironment,
    RemoteSession,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)

router = APIRouter(prefix="/api/v1/guacamole", tags=["guacamole-control"])
DBSession = Annotated[Session, Depends(get_db)]


class HospitalAccessStatusRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    browser_session_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    ticket_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    authorization_id: UUID


class HospitalAccessStatusResponse(ApiModel):
    enforced: bool
    permitted: bool


@router.post(
    "/hospital-access-status",
    dependencies=[Depends(require_guacamole_control)],
    response_model=HospitalAccessStatusResponse,
)
def hospital_access_status(
    payload: HospitalAccessStatusRequest, response: Response, session: DBSession
) -> HospitalAccessStatusResponse:
    response.headers["Cache-Control"] = "no-store"
    if not hospital_access_enforced():
        return HospitalAccessStatusResponse(enforced=False, permitted=False)
    current = utcnow()
    intent = GuacamoleLaunchIntent
    lease = WorkspaceLease
    claim = GuacamoleLaunchClaim
    committed = (
        select(claim.id)
        .where(
            claim.lease_id == lease.id,
            claim.id == payload.authorization_id,
            claim.launch_reference == intent.launch_reference,
            claim.state == "COMMITTED",
            claim.claim_expires_at > current,
            claim.browser_session_digest == payload.browser_session_digest,
            or_(
                and_(
                    claim.operation == "INITIAL_REDEEM",
                    intent.status == GuacamoleLaunchIntentStatus.PENDING,
                    lease.status.in_(
                        (WorkspaceLeaseStatus.LEASED, WorkspaceLeaseStatus.DISCONNECTED)
                    ),
                ),
                and_(
                    claim.operation == "RECONNECT",
                    intent.status == GuacamoleLaunchIntentStatus.CONNECTED,
                    lease.status == WorkspaceLeaseStatus.DISCONNECTED,
                ),
            ),
        )
        .correlate(lease, intent)
        .exists()
    )
    connected = (
        select(RemoteSession.id)
        .where(
            RemoteSession.lease_id == lease.id,
            RemoteSession.launch_reference == intent.launch_reference,
            RemoteSession.browser_session_digest == payload.browser_session_digest,
            RemoteSession.ticket_digest == payload.ticket_digest,
            RemoteSession.disconnected_at.is_(None),
        )
        .correlate(lease, intent)
        .exists()
    )
    permitted = session.scalar(
        select(lease.id)
        .join(intent, intent.lease_id == lease.id)
        .join(RemoteEnvironment, RemoteEnvironment.id == lease.remote_environment_id)
        .where(
            lease.id == payload.lease_id,
            intent.launch_reference == payload.launch_reference,
            lease.expected_end_at > current,
            or_(
                and_(
                    intent.status == GuacamoleLaunchIntentStatus.CONNECTED,
                    lease.status == WorkspaceLeaseStatus.IN_USE,
                    connected,
                ),
                and_(
                    intent.expires_at > current,
                    committed,
                ),
            ),
            hospital_scope_filter(
                lease.user_id, RemoteEnvironment.hospital_id, at=current, for_lease=True
            ),
        )
    )
    return HospitalAccessStatusResponse(enforced=True, permitted=permitted is not None)
