"""Private control-plane address decision, never part of a browser launch response."""

from datetime import timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.api.workspaces import require_guacamole_control
from app.db.models import utcnow
from app.guacamole.service import validate_open_claim
from app.proxmox.guest_network import AddressError, management_ip
from app.workspaces.network import AssetNetwork, resolve_for_open

router = APIRouter(prefix="/api/v1/guacamole", tags=["guacamole-control"])


class OpenRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    connection_id: str = Field(min_length=1, max_length=255)
    catalog_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    browser_session_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    authorization_id: UUID
    operation: Literal["INITIAL_REDEEM", "RECONNECT"]
    request_id: UUID


class OpenResponse(ApiModel):
    request_id: UUID
    lease_id: UUID
    connection_id: str
    mode: Literal["MANUAL", "AUTO"]
    hostname: str
    expires_at: str


@router.post("/guest-endpoint", dependencies=[Depends(require_guacamole_control)])
def guest_endpoint(
    payload: OpenRequest, response: Response, session: Annotated[Session, Depends(get_db)]
) -> OpenResponse:
    response.headers["Cache-Control"] = "no-store"
    scope = payload.model_dump(exclude={"request_id"})
    before, _ = validate_open_claim(session, **scope)
    policy = session.get(AssetNetwork, before, with_for_update=True)
    revision = (policy.mode, policy.revision) if policy else None
    # Do not hold access/lease locks or a MySQL repeatable-read snapshot over PVE IO.
    session.rollback()
    started = utcnow()
    host = resolve_for_open(session, before)
    session.commit()
    session.expire_all()
    after, deadline = validate_open_claim(session, **scope)
    final = session.get(AssetNetwork, after, with_for_update=True)
    current = (final.mode, final.revision) if final else None
    deadline = min(deadline, started + timedelta(seconds=10))
    if (before != after or revision != current or deadline <= utcnow()
            or (host is None and final and final.mode != "MANUAL")
            or (host is not None and (
                not final or final.mode != "AUTO" or final.reason or final.ipv4 != host
                or not final.observed_at or final.observed_at < started
            ))):
        raise AppError("GUACAMOLE_SESSION_CONFLICT", "Workspace changed during open", 409)
    if host is not None:
        try:
            ip = management_ip(host)
        except AddressError:
            raise AppError("RDP_ENDPOINT_UNAVAILABLE", "Address unavailable", 409) from None
        if str(ip) != host:
            raise AppError("RDP_ENDPOINT_UNAVAILABLE", "Address unavailable", 409)
    return OpenResponse(
        request_id=payload.request_id,
        lease_id=payload.lease_id,
        connection_id=payload.connection_id,
        mode="MANUAL" if host is None else "AUTO",
        hostname="" if host is None else host,
        expires_at=deadline.replace(tzinfo=timezone.utc).isoformat(),
    )
