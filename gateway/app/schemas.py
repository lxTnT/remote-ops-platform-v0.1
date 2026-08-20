from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.store import EventState


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LaunchRequest(StrictModel):
    connection_id: str = Field(min_length=1, max_length=255)
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    expires_at: datetime
    catalog_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")

    @field_validator("connection_id", "launch_reference")
    @classmethod
    def trim_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class LaunchResponse(StrictModel):
    launch_reference: str


class RevokeRequest(StrictModel):
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    reason: str = Field(pattern="^(LEASE_RELEASED|LEASE_EXPIRED|FORCE_RELEASED|USER_DISCONNECT)$")

    @field_validator("launch_reference")
    @classmethod
    def normalize_launch_reference(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("launch_reference must not be blank")
        return value


class RevokeResponse(StrictModel):
    launch_reference: str
    status: str


class Operation(str, Enum):
    INITIAL_REDEEM = "INITIAL_REDEEM"
    RECONNECT = "RECONNECT"


class AuthorizeResponse(StrictModel):
    authorization_id: UUID
    lease_id: UUID
    launch_reference: str
    operation: Operation
    lease_status: str
    expires_at: datetime
    claim_expires_at: datetime


class CommitResponse(StrictModel):
    authorization_id: UUID
    lease_id: UUID
    launch_reference: str
    status: str
    expires_at: datetime


class RedeemRequest(StrictModel):
    launch_reference: str = Field(min_length=1, max_length=255)
    redeem_attempt_id: UUID


class ReconnectRequest(StrictModel):
    reconnect_attempt_id: UUID


class ConnectEvent(StrictModel):
    lease_id: UUID
    connection_id: str = Field(min_length=1, max_length=255)
    launch_reference: str = Field(min_length=1, max_length=255)
    guacamole_session_id: str = Field(min_length=1, max_length=255)


class DisconnectEvent(StrictModel):
    lease_id: UUID
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    disconnect_reason: str | None = Field(default=None, max_length=64)


class ExtensionRedeemRequest(StrictModel):
    """Opaque browser bearers submitted by the Guacamole extension only."""

    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)
    catalog_digest: str = Field(pattern="^[0-9a-f]{64}$")


class ExtensionRedeemResponse(StrictModel):
    connection_id: str = Field(min_length=1, max_length=255)
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    operation: Operation
    expires_at: datetime


class ExtensionEventRequest(StrictModel):
    """Lifecycle event envelope accepted from the production extension."""

    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)
    event_type: Literal["connect", "disconnect"]
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    disconnect_reason: str | None = Field(default=None, max_length=64)


class ExtensionEventResponse(StrictModel):
    event_id: UUID
    status: EventState


class ExtensionSessionStatusRequest(StrictModel):
    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)


class ExtensionSessionStatusResponse(StrictModel):
    status: Literal["ACTIVE", "REVOKED", "EXPIRED"]
