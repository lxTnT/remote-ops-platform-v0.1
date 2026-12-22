from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from app.schemas import StrictModel

Actor = Literal["owner", "guest"]
OperationKind = Literal["prepare", "inspect", "grant", "control", "leave", "stop"]
CommandKind = Literal["prepare", "control", "leave", "stop", "none", "finished"]
CollaborationState = Literal["preparing", "active", "switching", "stopping", "closed", "unknown"]
ReceiptKind = Literal[
    "promoted", "original_closed", "opened", "closed", "never_opened", "desktop_retired",
    "owner_timeout",
]


class CollaborationOwnerTimeout(StrictModel):
    collaboration_id: UUID
    lease_id: UUID
    launch_reference: str
    original_tunnel_id: UUID
    runtime_generation: UUID
    epoch: int = Field(ge=1)


class CollaborationOperation(StrictModel):
    kind: OperationKind
    collaboration_id: UUID
    operation_id: UUID
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    original_tunnel_id: UUID
    actor: Actor
    expected_epoch: int | None = Field(default=None, ge=0)
    target: Actor | None = None
    stop_generation: UUID | None = None


class CollaborationSnapshot(StrictModel):
    state: CollaborationState
    epoch: int = Field(ge=0)
    revision: int = Field(default=0, ge=0)
    operation_observed: bool = False
    writer: Actor | None = None
    grant_reference: UUID | None = None
    stop_generation: UUID | None = None
    stop_operation_id: UUID | None = None
    runtime_generation: UUID | None = None
    witness_id: UUID | None = None
    owner_timed_out: StrictBool = False
    presence: Literal["owner", "both", "away"] | None = None
    owner_remaining_ms: int | None = Field(default=None, ge=0, le=120000)


class CollaborationAuthorization(StrictModel):
    owner_valid: StrictBool
    guest_valid: StrictBool
    owner_max_age_ms: int = Field(ge=0, le=10_000, strict=True)
    guest_max_age_ms: int = Field(ge=0, le=10_000, strict=True)


class CollaborationPoll(StrictModel):
    original_tunnel_id: UUID
    runtime_id: UUID
    presence: Literal["owner", "both", "away"] | None = None
    presence_epoch: int | None = Field(default=None, ge=1)
    owner_remaining_ms: int | None = Field(default=None, ge=0, le=120000)


class CollaborationCommand(CollaborationAuthorization):
    collaboration_id: UUID | None = None
    command_id: UUID | None = None
    epoch: int = 0
    kind: CommandKind = "none"
    stop_generation: UUID | None = None
    close_transport_ids: str = ""
    anchor_id: UUID | None = None
    original_tunnel_id: UUID | None = None


class CollaborationReceipt(StrictModel):
    collaboration_id: UUID
    runtime_id: UUID
    command_id: UUID | None = None
    epoch: int = Field(ge=0)
    kind: ReceiptKind
    transport_id: UUID
    stop_generation: UUID | None = None


class OrdinaryOpen(StrictModel):
    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)
    runtime_id: UUID
    transport_id: UUID


class OrdinaryEnd(OrdinaryOpen):
    kind: Literal["closed", "never_opened"]


class CollaborationHandoff(StrictModel):
    grant_reference: UUID
    browser_session: str | None = Field(default=None, min_length=1, max_length=512)


class CollaborationCookies(StrictModel):
    browser_ticket: str
    browser_session: str
    max_age_seconds: int = Field(ge=1)


class CollaborationRedeem(StrictModel):
    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)
    catalog_digest: str = Field(pattern="^[0-9a-f]{64}$")


class CollaborationAdmission(StrictModel):
    collaboration_id: UUID
    runtime_id: UUID
    epoch: int = Field(ge=0)
    reservation_id: UUID
    actor: Actor
    writable: bool
    input_allowed: bool
    original_tunnel_id: UUID
    expires_at: datetime
    lease_id: UUID


class CollaborationReserve(StrictModel):
    collaboration_id: UUID
    runtime_id: UUID
    epoch: int = Field(ge=0)
    reservation_id: UUID
    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)


class CollaborationReserved(CollaborationAuthorization):
    reserved: Literal[True] = True


class CollaborationClosed(StrictModel):
    collaboration_id: UUID
    lease_id: UUID
    launch_reference: str
    original_tunnel_id: UUID
    stop_generation: UUID
    operation_id: UUID
    runtime_generation: UUID
    witness_id: UUID
