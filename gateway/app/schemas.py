from __future__ import annotations

from datetime import datetime
from enum import Enum
from ipaddress import IPv4Address, IPv4Network
from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.store import EventState

FILE_TRANSFER_DRIVE_NAME = "RemoteOps-Files"


def _validate_event_text(value: str, *, field: str) -> str:
    if not value or any(ord(character) < 0x20 for character in value):
        raise ValueError(f"{field} must be a non-empty printable string")
    if value[0] in " \t" or value[-1] in " \t":
        raise ValueError(f"{field} must not have surrounding whitespace")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LaunchRequest(StrictModel):
    connection_id: str = Field(min_length=1, max_length=255)
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    expires_at: datetime
    catalog_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    collaboration_tracking: StrictBool = False

    @field_validator("connection_id", "launch_reference")
    @classmethod
    def trim_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class LaunchResponse(StrictModel):
    launch_reference: str


class RevokeReason(str, Enum):
    LEASE_RELEASED = "LEASE_RELEASED"
    LEASE_EXPIRED = "LEASE_EXPIRED"
    FORCE_RELEASED = "FORCE_RELEASED"
    USER_DISCONNECT = "USER_DISCONNECT"
    NEW_SESSION_AFTER_DISCONNECT = "NEW_SESSION_AFTER_DISCONNECT"


class RevokeRequest(StrictModel):
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    reason: RevokeReason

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
    # ``expires_at`` is the one-time handoff/launch bound.  A consumed
    # CONNECTED session uses this independent lease boundary instead.
    connected_expires_at: datetime
    claim_expires_at: datetime
    # Transfer fields are optional only for in-process legacy test doubles;
    # the HTTP ControlClient enforces their presence before parsing so an old
    # API/JAR combination remains fail-closed.  Safe defaults never enable a
    # direction or synthesize a BOTH policy.
    file_upload_enabled: bool = False
    file_download_enabled: bool = False
    file_transfer_label: str = "NO_FILE"
    file_transfer_drive_name: str = Field(
        default=FILE_TRANSFER_DRIVE_NAME, validate_default=True
    )
    file_transfer_drive_path: str | None = None
    file_transfer_create_drive_path: bool = True
    file_transfer_kill_switch_enabled: bool = True

    @field_validator("file_transfer_drive_name")
    @classmethod
    def require_approved_drive_name(cls, value: str) -> str:
        if value != FILE_TRANSFER_DRIVE_NAME:
            raise ValueError("file_transfer_drive_name is invalid")
        return value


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

    @field_validator("connection_id", "launch_reference", "guacamole_session_id")
    @classmethod
    def validate_identity_text(cls, value: str, info: ValidationInfo) -> str:
        return _validate_event_text(value, field=info.field_name or "identity")


class DisconnectEvent(StrictModel):
    lease_id: UUID
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    disconnect_reason: str | None = Field(default=None, max_length=64)

    @field_validator("guacamole_session_id")
    @classmethod
    def validate_identity_text(cls, value: str) -> str:
        return _validate_event_text(value, field="guacamole_session_id")

    @field_validator("disconnect_reason")
    @classmethod
    def validate_reason(cls, value: str | None) -> str | None:
        if value is not None:
            _validate_event_text(value, field="disconnect_reason")
        return value


class ExtensionRedeemRequest(StrictModel):
    """Opaque browser bearers submitted by the Guacamole extension only."""

    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)
    catalog_digest: str = Field(pattern="^[0-9a-f]{64}$")


class GuestEndpointRequest(ExtensionRedeemRequest):
    request_id: UUID
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    connection_id: str = Field(min_length=1, max_length=255)


class GuestEndpointResponse(StrictModel):
    request_id: UUID
    lease_id: UUID
    connection_id: str = Field(min_length=1, max_length=255)
    mode: Literal["AUTO", "MANUAL"]
    hostname: str
    expires_at: datetime

    @model_validator(mode="after")
    def validate_address(self) -> GuestEndpointResponse:
        if self.expires_at.tzinfo is None:
            raise ValueError("missing endpoint deadline")
        if self.mode == "MANUAL":
            if self.hostname != "":
                raise ValueError("unexpected manual host")
        else:
            ip = IPv4Address(self.hostname)
            if str(ip) != self.hostname or not any(
                ip in IPv4Network(block)
                for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            ):
                raise ValueError("invalid guest host")
        return self


class ExtensionRedeemResponse(StrictModel):
    endpoint_contract: Literal["live-v1"]
    connection_id: str = Field(min_length=1, max_length=255)
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    operation: Operation
    expires_at: datetime
    collaboration_tracking: StrictBool = False
    file_upload_enabled: bool = False
    file_download_enabled: bool = False
    file_transfer_label: str = "NO_FILE"
    file_transfer_drive_name: str = Field(
        default=FILE_TRANSFER_DRIVE_NAME, validate_default=True
    )
    file_transfer_drive_path: str | None = None
    file_transfer_create_drive_path: bool = True
    file_transfer_kill_switch_enabled: bool = True

    @field_validator("file_transfer_drive_name")
    @classmethod
    def require_approved_drive_name(cls, value: str) -> str:
        if value != FILE_TRANSFER_DRIVE_NAME:
            raise ValueError("file_transfer_drive_name is invalid")
        return value


class TransferPolicyResponse(StrictModel):
    file_upload_enabled: bool
    file_download_enabled: bool
    file_transfer_label: str
    file_transfer_drive_name: str
    file_transfer_drive_path: str | None
    file_transfer_create_drive_path: bool
    file_transfer_kill_switch_enabled: bool

    @field_validator("file_transfer_drive_name")
    @classmethod
    def require_approved_drive_name(cls, value: str) -> str:
        if value != FILE_TRANSFER_DRIVE_NAME:
            raise ValueError("file_transfer_drive_name is invalid")
        return value


class TransferStatusResponse(StrictModel):
    """Versioned live transfer admission state from the control API."""

    contract_version: Literal["v1"]
    # Explicitly identifies which activity set the receiver must fence when
    # this status is unsafe.  It is never inferred from a reason string.
    scope: Literal["LEASE", "GLOBAL"]
    kill_switch_enabled: bool
    state_version: int = Field(ge=0, le=(1 << 63) - 1)
    lease_transfer_allowed: bool
    lease_status: Literal["LEASED", "IN_USE", "DISCONNECTED", "UNKNOWN"]
    reason_code: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Z0-9][A-Z0-9_]{0,63}$",
    )
    observed_at: datetime


class ExtensionEventRequest(StrictModel):
    """Lifecycle event envelope accepted from the production extension."""

    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)
    event_type: Literal["connect", "disconnect"]
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    disconnect_reason: str | None = Field(default=None, max_length=64)

    @field_validator("guacamole_session_id")
    @classmethod
    def validate_identity_text(cls, value: str) -> str:
        return _validate_event_text(value, field="guacamole_session_id")

    @model_validator(mode="after")
    def validate_reason_for_disconnect(self) -> ExtensionEventRequest:
        if self.event_type == "disconnect" and self.disconnect_reason is not None:
            _validate_event_text(self.disconnect_reason, field="disconnect_reason")
        return self


class ExtensionEventResponse(StrictModel):
    event_id: UUID
    status: EventState


class ExtensionTransferEventRequest(StrictModel):
    """Authenticated exact protocol transfer event from the Java extension."""

    collaboration_runtime_id: UUID | None = None

    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    transfer_id: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._:-]{1,255}$")
    direction: Literal["UPLOAD", "DOWNLOAD"]
    status: Literal["STARTED", "COMPLETED", "FAILED", "CANCELLED"]
    byte_count: int = Field(default=0, ge=0)
    extension: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$",
    )
    reason_code: str = Field(min_length=1, max_length=64)
    # The extension derives this digest before crossing the control-plane
    # boundary. Raw filenames are never accepted by or persisted in Gateway.
    file_name_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_zero_evidence(self) -> ExtensionTransferEventRequest:
        if self.reason_code in {"TRANSFER_ZERO_BYTES", "TRANSFER_NO_BLOB"} and (
            self.status != "COMPLETED" or "byte_count" not in self.model_fields_set
            or self.byte_count != 0
        ):
            raise ValueError("Inconsistent transfer byte evidence")
        return self


class ExtensionSessionStatusRequest(StrictModel):
    browser_ticket: str = Field(min_length=1, max_length=512)
    browser_session: str = Field(min_length=1, max_length=512)


class ExtensionTransferStatusRequest(ExtensionSessionStatusRequest):
    collaboration_runtime_id: UUID | None = None
    guacamole_session_id: UUID | None = None

    @model_validator(mode="after")
    def require_complete_transport_binding(self) -> ExtensionTransferStatusRequest:
        if (self.collaboration_runtime_id is None) != (self.guacamole_session_id is None):
            raise ValueError("collaboration transport binding is incomplete")
        return self


class ExtensionSessionStatusResponse(StrictModel):
    status: Literal["ACTIVE", "REVOKED", "EXPIRED"]


class ExtensionTransferStatusResponse(TransferStatusResponse):
    """Live status returned to the production extension without caching."""
