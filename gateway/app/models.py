from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, Index, Integer, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import BINARY, DATETIME
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class UUIDBinary(TypeDecorator[uuid.UUID]):
    impl = BINARY(16)
    cache_ok = True

    def process_bind_param(self, value: uuid.UUID | str | None, dialect: Any) -> bytes | None:
        if value is None:
            return None
        return (value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))).bytes

    def process_result_value(self, value: bytes | None, dialect: Any) -> uuid.UUID | None:
        return uuid.UUID(bytes=value) if value is not None else None


class Base(DeclarativeBase):
    pass


class LaunchRow(Base):
    __tablename__ = "gateway_launches"
    launch_reference: Mapped[str] = mapped_column(String(255), primary_key=True)
    lease_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    connection_id: Mapped[str] = mapped_column(String(255), nullable=False)
    catalog_digest: Mapped[str | None] = mapped_column(String(64))
    collaboration_tracking: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="0"
    )
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="ISSUED")
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    __table_args__ = (Index("ix_gateway_launches_lease_id", "lease_id"),)


class BrowserSessionRow(Base):
    __tablename__ = "gateway_browser_sessions"
    id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), primary_key=True)
    lease_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    session_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    handoff_location: Mapped[str | None] = mapped_column(String(1024))
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    __table_args__ = (Index("ix_gateway_browser_sessions_launch", "launch_reference"),)


class BrowserTicketRow(Base):
    __tablename__ = "gateway_browser_tickets"
    ticket_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False, unique=True)
    session_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    attempt_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    operation: Mapped[str] = mapped_column(String(20), nullable=False)
    authorization_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="READY")
    handoff_location: Mapped[str | None] = mapped_column(String(1024))
    handoff_claim_expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    __table_args__ = (
        UniqueConstraint("attempt_id", "operation", name="uq_gateway_ticket_attempt"),
    )


class ClaimRow(Base):
    __tablename__ = "gateway_claims"
    authorization_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), primary_key=True)
    lease_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    attempt_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    operation: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="AUTHORIZED")
    browser_session_digest: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        UniqueConstraint(
            "launch_reference", "attempt_id", "operation", name="uq_gateway_claim_attempt"
        ),
    )


class EventRow(Base):
    __tablename__ = "gateway_event_outbox"
    event_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(768), nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)
    lease_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    guacamole_session_id: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    body_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="READY")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    last_error_class: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    predecessor_key: Mapped[str | None] = mapped_column(String(768))
    ticket_digest: Mapped[str | None] = mapped_column(String(64))
    browser_session_digest: Mapped[str | None] = mapped_column(String(64))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    last_error_http_status: Mapped[int | None] = mapped_column(SmallInteger)
    __table_args__ = (
        Index("ix_gateway_event_outbox_ready", "status", "next_attempt_at"),
        Index("ix_gateway_event_outbox_predecessor", "predecessor_key"),
    )


class CollaborationRow(Base):
    __tablename__ = "gateway_collaborations"

    id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), primary_key=True)
    lease_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    original_tunnel_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False, unique=True)
    runtime_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    anchor_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    selected_writer: Mapped[str | None] = mapped_column(String(8))
    writer: Mapped[str | None] = mapped_column(String(8))
    guest_departed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    command_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    command_kind: Mapped[str | None] = mapped_column(String(16))
    command_target: Mapped[str | None] = mapped_column(String(8))
    close_transport_ids: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stop_generation: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    desktop_retired: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    witness_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    witness_delivered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class CollaborationTransportRow(Base):
    __tablename__ = "gateway_collaboration_transports"

    id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), primary_key=True)
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    collaboration_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    runtime_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(String(8), nullable=False)
    writable: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    browser_session_digest: Mapped[str | None] = mapped_column(String(64))
    browser_ticket_digest: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    close_command_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    close_epoch: Mapped[int | None] = mapped_column(Integer)
    close_stop_generation: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    __table_args__ = (
        Index("ix_gateway_collab_transport_launch", "launch_reference"),
        Index("ix_gateway_collab_transport_browser", "browser_session_digest"),
        Index("ix_gateway_collab_transport_ticket", "browser_ticket_digest"),
    )


class CollaborationOperationRow(Base):
    __tablename__ = "gateway_collaboration_operations"

    id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), primary_key=True)
    collaboration_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    grant_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    command_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    close_transport_ids: Mapped[str] = mapped_column(Text, nullable=False)
    stop_generation: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    result: Mapped[str] = mapped_column(Text, nullable=False)
