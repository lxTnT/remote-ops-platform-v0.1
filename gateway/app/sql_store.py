from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from uuid import UUID

from sqlalchemy import and_, create_engine, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.canonical import canonical_json_text
from app.collaboration_transfer import TRANSFER_EVENT_PREFIX, start_not_admitted
from app.errors import GatewayError
from app.models import (
    Base,
    BrowserSessionRow,
    BrowserTicketRow,
    ClaimRow,
    CollaborationRow,
    EventRow,
    LaunchRow,
)
from app.store import (
    DISCONNECT_REVOKE_PENDING,
    BrowserSession,
    BrowserTicket,
    ClaimRecord,
    EventState,
    LaunchRecord,
    LaunchState,
    OutboxEvent,
    TicketState,
    _event_retry_budget_exhausted,
    _event_retry_review_code,
    explicit_dead_letter_predecessor_compatible,
    is_pending_connect_key,
    parse_pending_connect_key,
    utcnow,
    v1_event_replay_compatible,
)


def _naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc)


class SqlAlchemyStore:
    """MySQL 8.4/InnoDB production store for Gateway facts.

    A new session is used per operation.  Locking is done with ``FOR UPDATE``
    inside the operation transaction; this is deliberately not an in-memory or
    SQLite compatibility implementation.
    """

    def __init__(self, database_url: str) -> None:
        self.engine = create_engine(database_url, pool_pre_ping=True, hide_parameters=True)
        self.sessions = sessionmaker(bind=self.engine, class_=Session, expire_on_commit=False)
        # MySQL waits only briefly for the per-tunnel advisory lock.  A
        # caller that receives the explicit 503 can retry with its own bounded
        # policy; this prevents a close event from tying up a worker while a
        # competing lifecycle transaction is finishing.  Tests may set this
        # private seam to zero to inject a deterministic collision.
        self._event_lock_timeout_seconds = 10

    @staticmethod
    def _event_lock_name(guacamole_session_id: str) -> str:
        return (
            "remote-ops-gateway:"
            + hashlib.sha256(guacamole_session_id.encode("utf-8")).hexdigest()[:32]
        )

    def initialize_schema(self) -> None:
        Base.metadata.create_all(self.engine)

    @staticmethod
    def _launch(row: LaunchRow) -> LaunchRecord:
        return LaunchRecord(
            launch_reference=row.launch_reference,
            lease_id=row.lease_id,
            connection_id=row.connection_id,
            catalog_digest=row.catalog_digest,
            collaboration_tracking=row.collaboration_tracking,
            expires_at=_aware(row.expires_at),
            fingerprint=row.fingerprint,
            state=LaunchState(row.state),
            created_at=_aware(row.created_at),
        )

    def issue_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        connection_id: str,
        catalog_digest: str | None,
        expires_at: datetime,
        fingerprint: str,
        collaboration_tracking: bool = False,
    ) -> LaunchRecord:
        with self.sessions() as session:
            now = utcnow()
            row = session.scalar(
                select(LaunchRow)
                .where(LaunchRow.launch_reference == launch_reference)
                .with_for_update()
            )
            if row:
                if row.state == LaunchState.REVOKED.value:
                    if _aware(row.expires_at) <= now and not row.collaboration_tracking:
                        session.query(BrowserSessionRow).filter(
                            BrowserSessionRow.launch_reference == launch_reference
                        ).update({"active": 0}, synchronize_session=False)
                        row.lease_id = lease_id
                        row.connection_id = connection_id
                        row.catalog_digest = catalog_digest
                        row.collaboration_tracking = collaboration_tracking
                        row.expires_at = _naive(expires_at)
                        row.fingerprint = fingerprint
                        row.state = LaunchState.ISSUED.value
                        row.created_at = _naive(now)
                        session.commit()
                        return self._launch(row)
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                if row.state == LaunchState.ISSUED.value and _aware(row.expires_at) <= now:
                    row.state = LaunchState.EXPIRED.value
                    session.commit()
                    raise GatewayError(
                        "GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409
                    )
                if any(
                    [
                        row.lease_id != lease_id,
                        row.connection_id != connection_id,
                        row.catalog_digest != catalog_digest,
                        row.collaboration_tracking != collaboration_tracking,
                        _aware(row.expires_at) != expires_at,
                        row.fingerprint != fingerprint,
                    ]
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                return self._launch(row)
            row = LaunchRow(
                launch_reference=launch_reference,
                lease_id=lease_id,
                connection_id=connection_id,
                catalog_digest=catalog_digest,
                collaboration_tracking=collaboration_tracking,
                expires_at=_naive(expires_at),
                fingerprint=fingerprint,
                created_at=_naive(utcnow()),
            )
            session.add(row)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.scalar(
                    select(LaunchRow)
                    .where(LaunchRow.launch_reference == launch_reference)
                    .with_for_update()
                )
                if existing is None:
                    raise
                if existing.state == LaunchState.REVOKED.value:
                    if _aware(existing.expires_at) <= now and not existing.collaboration_tracking:
                        session.query(BrowserSessionRow).filter(
                            BrowserSessionRow.launch_reference == launch_reference
                        ).update({"active": 0}, synchronize_session=False)
                        existing.lease_id = lease_id
                        existing.connection_id = connection_id
                        existing.catalog_digest = catalog_digest
                        existing.collaboration_tracking = collaboration_tracking
                        existing.expires_at = _naive(expires_at)
                        existing.fingerprint = fingerprint
                        existing.state = LaunchState.ISSUED.value
                        existing.created_at = _naive(now)
                        session.commit()
                        return self._launch(existing)
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    ) from None
                if (
                    existing.state == LaunchState.ISSUED.value
                    and _aware(existing.expires_at) <= now
                ):
                    existing.state = LaunchState.EXPIRED.value
                    session.commit()
                    raise GatewayError(
                        "GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409
                    ) from None
                if any(
                    [
                        existing.lease_id != lease_id,
                        existing.connection_id != connection_id,
                        existing.catalog_digest != catalog_digest,
                        existing.collaboration_tracking != collaboration_tracking,
                        _aware(existing.expires_at) != expires_at,
                        existing.fingerprint != fingerprint,
                    ]
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    ) from None
                session.commit()
                return self._launch(existing)
            return self._launch(row)

    def revoke_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        expires_at: datetime,
        reason: str = "LEASE_RELEASED",
    ) -> None:
        # The API outbox owns the durable business reason; Gateway persistence
        # only records the revoked launch tombstone and invalidates tickets.
        del reason
        with self.sessions() as session:
            row = session.scalar(
                select(LaunchRow)
                .where(LaunchRow.launch_reference == launch_reference)
                .with_for_update()
            )
            if row and row.lease_id != lease_id:
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            if row is None:
                row = LaunchRow(
                    launch_reference=launch_reference,
                    lease_id=lease_id,
                    connection_id="",
                    catalog_digest=None,
                    expires_at=_naive(expires_at),
                    fingerprint="",
                    state=LaunchState.REVOKED.value,
                    created_at=_naive(utcnow()),
                )
                session.add(row)
                try:
                    session.flush()
                except IntegrityError:
                    session.rollback()
                    row = session.scalar(
                        select(LaunchRow)
                        .where(LaunchRow.launch_reference == launch_reference)
                        .with_for_update()
                    )
                    if row is None:
                        raise
                    if row.lease_id != lease_id:
                        raise GatewayError(
                            "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                        ) from None
            if row.collaboration_tracking:
                collaboration = session.scalar(
                    select(CollaborationRow)
                    .where(CollaborationRow.launch_reference == launch_reference)
                    .with_for_update()
                )
                if collaboration is not None and collaboration.state not in {"stopping", "closed"}:
                    raise GatewayError(
                        "COLLABORATION_STOP_REQUIRED",
                        "Collaboration closure has not been fenced",
                        503,
                    )
            row.state = LaunchState.REVOKED.value
            if _aware(row.expires_at) < expires_at:
                row.expires_at = _naive(expires_at)
            # Keep launch, browser session and ticket lifecycle facts in one
            # transaction.  A launch state alone is insufficient: the
            # Guacamole extension polls the durable browser-session flag, and
            # reconnect must fail after a revoke even if the old cookie is
            # still present in the browser.
            session.query(BrowserSessionRow).filter(
                BrowserSessionRow.launch_reference == row.launch_reference,
                BrowserSessionRow.lease_id == lease_id,
            ).update({"active": 0}, synchronize_session=False)
            session.query(BrowserTicketRow).filter(
                BrowserTicketRow.launch_reference == row.launch_reference
            ).update({"state": TicketState.REVOKED.value}, synchronize_session=False)
            session.commit()

    def get_launch(self, reference: str) -> LaunchRecord | None:
        with self.sessions() as session:
            row = session.get(LaunchRow, reference)
            return self._launch(row) if row else None

    @staticmethod
    def _session(row: BrowserSessionRow) -> BrowserSession:
        return BrowserSession(
            id=row.id,
            lease_id=row.lease_id,
            launch_reference=row.launch_reference,
            session_digest=row.session_digest,
            expires_at=_aware(row.expires_at),
            handoff_location=row.handoff_location,
            active=bool(row.active),
            created_at=_aware(row.created_at),
        )

    def get_session(self, session_id: UUID) -> BrowserSession | None:
        with self.sessions() as session:
            row = session.get(BrowserSessionRow, session_id)
            return self._session(row) if row else None

    def find_session_by_digest(self, session_digest: str) -> BrowserSession | None:
        with self.sessions() as session:
            row = session.scalar(
                select(BrowserSessionRow).where(BrowserSessionRow.session_digest == session_digest)
            )
            return self._session(row) if row else None

    @staticmethod
    def _ticket(row: BrowserTicketRow) -> BrowserTicket:
        return BrowserTicket(
            id=row.id,
            session_id=row.session_id,
            launch_reference=row.launch_reference,
            ticket_digest=row.ticket_digest,
            attempt_id=row.attempt_id,
            operation=row.operation,
            expires_at=_aware(row.expires_at),
            state=TicketState(row.state),
            handoff_location=row.handoff_location,
            handoff_claim_expires_at=(
                _aware(row.handoff_claim_expires_at) if row.handoff_claim_expires_at else None
            ),
            authorization_id=row.authorization_id,
        )

    def find_ticket(self, ticket_digest: str) -> BrowserTicket | None:
        with self.sessions() as session:
            row = session.get(BrowserTicketRow, ticket_digest)
            return self._ticket(row) if row else None

    def find_ticket_by_attempt(self, attempt_id: UUID, operation: str) -> BrowserTicket | None:
        with self.sessions() as session:
            row = session.scalar(
                select(BrowserTicketRow).where(
                    BrowserTicketRow.attempt_id == attempt_id,
                    BrowserTicketRow.operation == operation,
                )
            )
            return self._ticket(row) if row else None

    def create_session(self, item: BrowserSession) -> None:
        with self.sessions() as session:
            launch = session.scalar(
                select(LaunchRow)
                .where(LaunchRow.launch_reference == item.launch_reference)
                .with_for_update()
            )
            if (
                launch is None
                or launch.lease_id != item.lease_id
                or launch.state != LaunchState.ISSUED.value
                or _aware(launch.expires_at) <= utcnow()
            ):
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            existing = session.get(BrowserSessionRow, item.id)
            if existing is not None:
                if (
                    existing.session_digest != item.session_digest
                    or existing.lease_id != item.lease_id
                    or existing.launch_reference != item.launch_reference
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                return
            session.add(
                BrowserSessionRow(
                    id=item.id,
                    lease_id=item.lease_id,
                    launch_reference=item.launch_reference,
                    session_digest=item.session_digest,
                    expires_at=_naive(item.expires_at),
                    active=1,
                    created_at=_naive(item.created_at),
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.get(BrowserSessionRow, item.id)
                if existing is None or existing.session_digest != item.session_digest:
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    ) from None

    def create_session_and_ticket(
        self, session_item: BrowserSession, ticket_item: BrowserTicket
    ) -> None:
        """Persist the browser session and pending ticket atomically."""

        with self.sessions() as session:
            # Serialize creation with revoke_launch on the launch row.  If
            # revoke wins first, no new active browser session may be inserted
            # after the revoke transaction has invalidated its predecessors;
            # if creation wins first, revoke waits and deactivates this row in
            # the same durable lifecycle transaction.
            launch = session.scalar(
                select(LaunchRow)
                .where(LaunchRow.launch_reference == session_item.launch_reference)
                .with_for_update()
            )
            if (
                launch is None
                or launch.lease_id != session_item.lease_id
                or launch.state != LaunchState.ISSUED.value
                or _aware(launch.expires_at) <= utcnow()
            ):
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            existing_session = session.get(BrowserSessionRow, session_item.id)
            if existing_session is None:
                session.add(
                    BrowserSessionRow(
                        id=session_item.id,
                        lease_id=session_item.lease_id,
                        launch_reference=session_item.launch_reference,
                        session_digest=session_item.session_digest,
                        expires_at=_naive(session_item.expires_at),
                        active=1,
                        created_at=_naive(session_item.created_at),
                    )
                )
            elif (
                existing_session.session_digest != session_item.session_digest
                or existing_session.lease_id != session_item.lease_id
                or existing_session.launch_reference != session_item.launch_reference
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)

            existing_ticket = session.get(BrowserTicketRow, ticket_item.ticket_digest)
            if existing_ticket is None:
                existing_ticket = session.scalar(
                    select(BrowserTicketRow).where(
                        BrowserTicketRow.attempt_id == ticket_item.attempt_id,
                        BrowserTicketRow.operation == ticket_item.operation,
                    )
                )
            if existing_ticket is None:
                session.add(
                    BrowserTicketRow(
                        ticket_digest=ticket_item.ticket_digest,
                        id=ticket_item.id,
                        session_id=ticket_item.session_id,
                        launch_reference=ticket_item.launch_reference,
                        attempt_id=ticket_item.attempt_id,
                        operation=ticket_item.operation,
                        authorization_id=ticket_item.authorization_id,
                        expires_at=_naive(ticket_item.expires_at),
                        state=ticket_item.state.value,
                    )
                )
            elif (
                existing_ticket.session_id != ticket_item.session_id
                or existing_ticket.launch_reference != ticket_item.launch_reference
                or existing_ticket.authorization_id != ticket_item.authorization_id
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing_session = session.get(BrowserSessionRow, session_item.id)
                existing_ticket = session.scalar(
                    select(BrowserTicketRow).where(
                        BrowserTicketRow.attempt_id == ticket_item.attempt_id,
                        BrowserTicketRow.operation == ticket_item.operation,
                    )
                )
                if (
                    existing_session is None
                    or existing_ticket is None
                    or existing_session.session_digest != session_item.session_digest
                    or existing_ticket.session_id != ticket_item.session_id
                    or existing_ticket.authorization_id != ticket_item.authorization_id
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    ) from None
                session.commit()

    def create_ticket(self, item: BrowserTicket) -> None:
        with self.sessions() as session:
            existing = session.get(BrowserTicketRow, item.ticket_digest)
            if existing is not None:
                if (
                    existing.session_id != item.session_id
                    or existing.attempt_id != item.attempt_id
                    or existing.operation != item.operation
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                return
            session.add(
                BrowserTicketRow(
                    ticket_digest=item.ticket_digest,
                    id=item.id,
                    session_id=item.session_id,
                    launch_reference=item.launch_reference,
                    attempt_id=item.attempt_id,
                    operation=item.operation,
                    authorization_id=item.authorization_id,
                    expires_at=_naive(item.expires_at),
                    state=item.state.value,
                    handoff_claim_expires_at=(
                        _naive(item.handoff_claim_expires_at)
                        if item.handoff_claim_expires_at
                        else None
                    ),
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.get(BrowserTicketRow, item.ticket_digest)
                if existing is None:
                    existing = session.scalar(
                        select(BrowserTicketRow).where(
                            BrowserTicketRow.attempt_id == item.attempt_id,
                            BrowserTicketRow.operation == item.operation,
                        )
                    )
                if (
                    existing is None
                    or existing.session_id != item.session_id
                    or existing.launch_reference != item.launch_reference
                    or existing.authorization_id != item.authorization_id
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    ) from None

    def revoke_ticket(self, ticket_digest: str) -> None:
        with self.sessions() as session:
            session.query(BrowserTicketRow).filter(
                BrowserTicketRow.ticket_digest == ticket_digest
            ).update({"state": TicketState.REVOKED.value})
            session.commit()

    def set_ticket_consumed(self, ticket_digest: str, location: str) -> bool:
        with self.sessions() as session:
            row = session.scalar(
                select(BrowserTicketRow)
                .where(
                    BrowserTicketRow.ticket_digest == ticket_digest,
                    BrowserTicketRow.state == TicketState.CONSUMING.value,
                )
                .with_for_update()
            )
            if row is None:
                session.commit()
                return False
            row.state = TicketState.CONSUMED.value
            row.handoff_location = location
            row.handoff_claim_expires_at = None
            session.query(BrowserSessionRow).filter(BrowserSessionRow.id == row.session_id).update(
                {"handoff_location": location}
            )
            session.commit()
            return True

    def set_ticket_ready(self, ticket_digest: str) -> bool:
        with self.sessions() as session:
            row = session.scalar(
                select(BrowserTicketRow)
                .where(BrowserTicketRow.ticket_digest == ticket_digest)
                .with_for_update()
            )
            if row is None:
                session.commit()
                return False
            if row.state == TicketState.PENDING.value:
                row.state = TicketState.READY.value
                session.commit()
                return True
            session.commit()
            return row.state in {TicketState.READY.value, TicketState.CONSUMED.value}

    def claim_ticket_handoff(
        self, ticket_digest: str, *, now: datetime, lease_seconds: int
    ) -> BrowserTicket | None:
        with self.sessions() as session:
            row = session.scalar(
                select(BrowserTicketRow)
                .where(BrowserTicketRow.ticket_digest == ticket_digest)
                .with_for_update()
            )
            if row is None:
                return None
            if (
                row.state == TicketState.CONSUMING.value
                and row.handoff_claim_expires_at is not None
                and row.handoff_claim_expires_at <= _naive(now)
            ):
                row.state = TicketState.READY.value
                row.handoff_claim_expires_at = None
            if row.state != TicketState.READY.value:
                return None
            row.state = TicketState.CONSUMING.value
            row.handoff_claim_expires_at = _naive(now + timedelta(seconds=lease_seconds))
            item = self._ticket(row)
            session.commit()
            return item

    def release_ticket_handoff(self, ticket_digest: str) -> None:
        with self.sessions() as session:
            session.query(BrowserTicketRow).filter(
                BrowserTicketRow.ticket_digest == ticket_digest,
                BrowserTicketRow.state == TicketState.CONSUMING.value,
            ).update(
                {
                    "state": TicketState.READY.value,
                    "handoff_claim_expires_at": None,
                }
            )
            session.commit()

    def deactivate_session(self, session_id: UUID) -> None:
        with self.sessions() as session:
            session.query(BrowserSessionRow).filter(BrowserSessionRow.id == session_id).update(
                {"active": 0}
            )
            session.commit()

    def reap_expired_unconnected_sessions(self, *, now: datetime, grace_seconds: int) -> int:
        """Deactivate failed browser handoffs without killing known tunnels.

        ``expires_at`` is the connected lease boundary after authorize.  The
        one-time handoff remains bounded by the browser ticket.  A connect
        outbox fact protects an established session from this cleanup; only an
        expired session with no non-terminal connect event is safe to mark
        inactive.
        """

        cutoff = _naive(now - timedelta(seconds=grace_seconds))
        terminal_states = (EventState.DEAD_LETTER.value, EventState.CANCELLED.value)
        changed = 0
        with self.sessions() as session:
            rows = session.scalars(
                select(BrowserSessionRow)
                .where(
                    BrowserSessionRow.active == 1,
                    BrowserSessionRow.expires_at <= cutoff,
                )
                .with_for_update()
            ).all()
            for row in rows:
                has_connect_fact = session.scalar(
                    select(EventRow.event_id)
                    .where(
                        EventRow.event_type == "connect",
                        EventRow.lease_id == row.lease_id,
                        EventRow.launch_reference == row.launch_reference,
                        EventRow.status.not_in(terminal_states),
                    )
                    .limit(1)
                )
                if has_connect_fact is None:
                    row.active = 0
                    changed += 1
            session.commit()
        return changed

    def find_connect_event_key(
        self,
        *,
        lease_id: UUID,
        guacamole_session_id: str,
        launch_reference: str | None = None,
    ) -> str | None:
        with self.sessions() as session:
            filters = [
                EventRow.event_type == "connect",
                EventRow.lease_id == lease_id,
                EventRow.guacamole_session_id == guacamole_session_id,
            ]
            if launch_reference is not None:
                filters.append(EventRow.launch_reference == launch_reference)
            row = session.scalar(select(EventRow.event_key).where(*filters))
            return row

    def find_event(self, event_key: str) -> OutboxEvent | None:
        with self.sessions() as session:
            row = session.scalar(select(EventRow).where(EventRow.event_key == event_key))
            return self._event(row) if row is not None else None

    @staticmethod
    def _claim(row: ClaimRow) -> ClaimRecord:
        return ClaimRecord(
            authorization_id=row.authorization_id,
            lease_id=row.lease_id,
            launch_reference=row.launch_reference,
            attempt_id=row.attempt_id,
            operation=row.operation,
            expires_at=_aware(row.expires_at),
            state=row.state,
            browser_session_digest=row.browser_session_digest,
        )

    def find_claim(
        self, launch_reference: str, attempt_id: UUID, operation: str
    ) -> ClaimRecord | None:
        with self.sessions() as session:
            row = session.scalar(
                select(ClaimRow).where(
                    ClaimRow.launch_reference == launch_reference,
                    ClaimRow.attempt_id == attempt_id,
                    ClaimRow.operation == operation,
                )
            )
            return self._claim(row) if row else None

    def find_claim_by_id(self, claim_id: UUID) -> ClaimRecord | None:
        with self.sessions() as session:
            row = session.get(ClaimRow, claim_id)
            return self._claim(row) if row else None

    def create_claim(self, item: ClaimRecord) -> None:
        with self.sessions() as session:
            session.add(
                ClaimRow(
                    authorization_id=item.authorization_id,
                    lease_id=item.lease_id,
                    launch_reference=item.launch_reference,
                    attempt_id=item.attempt_id,
                    operation=item.operation,
                    expires_at=_naive(item.expires_at),
                    state=item.state,
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.scalar(
                    select(ClaimRow)
                    .where(
                        ClaimRow.launch_reference == item.launch_reference,
                        ClaimRow.attempt_id == item.attempt_id,
                        ClaimRow.operation == item.operation,
                    )
                    .with_for_update()
                )
                if (
                    existing is None
                    or existing.authorization_id != item.authorization_id
                    or existing.lease_id != item.lease_id
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    ) from None
                session.commit()

    def commit_claim(self, claim_id: UUID, session_digest: str) -> None:
        with self.sessions() as session:
            row = session.scalar(
                select(ClaimRow).where(ClaimRow.authorization_id == claim_id).with_for_update()
            )
            if row is None or row.expires_at <= _naive(utcnow()):
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            if row.state == "COMMITTED" and row.browser_session_digest != session_digest:
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            if row.state not in {"AUTHORIZED", "COMMITTED"}:
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            row.state = "COMMITTED"
            row.browser_session_digest = session_digest
            session.commit()

    def enqueue_event(self, item: OutboxEvent) -> OutboxEvent:
        with self.sessions() as session:
            same_id = session.scalar(
                select(EventRow).where(EventRow.event_id == item.event_id).with_for_update()
            )
            if same_id is not None:
                if same_id.event_key != item.event_key or same_id.body_sha256 != item.body_sha256:
                    raise GatewayError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
                return self._event(same_id)
            row = session.scalar(
                select(EventRow).where(EventRow.event_key == item.event_key).with_for_update()
            )
            if row:
                if row.body_sha256 != item.body_sha256:
                    if v1_event_replay_compatible(row_item := self._event(row), item):
                        session.commit()
                        return row_item
                    row.status = EventState.DEAD_LETTER.value
                    row.last_error_class = "EVENT_PAYLOAD_CONFLICT"
                    row.lease_owner = None
                    row.lease_expires_at = None
                    session.commit()
                    raise GatewayError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
                return self._event(row)
            if item.event_type == "connect" and item.launch_reference:
                terminal_disconnect = session.scalar(
                    select(EventRow.event_id)
                    .where(
                        EventRow.event_type == "disconnect",
                        EventRow.lease_id == item.lease_id,
                        EventRow.launch_reference == item.launch_reference,
                        EventRow.guacamole_session_id == item.guacamole_session_id,
                        EventRow.status == EventState.DELIVERED.value,
                    )
                    .with_for_update()
                )
                if terminal_disconnect is not None:
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT",
                        "Guacamole session conflicts",
                        409,
                        diagnostic_reason="TERMINAL_DISCONNECT_ORDER",
                        diagnostic_tunnel_hash=hashlib.sha256(
                            item.guacamole_session_id.encode("utf-8")
                        ).hexdigest()[:12],
                    )
            session.add(
                EventRow(
                    event_id=item.event_id,
                    event_key=item.event_key,
                    event_type=item.event_type,
                    lease_id=item.lease_id,
                    launch_reference=item.launch_reference,
                    guacamole_session_id=item.guacamole_session_id,
                    body=canonical_json_text(item.body),
                    body_sha256=item.body_sha256,
                    status=item.status.value,
                    attempts=0,
                    next_attempt_at=_naive(item.next_attempt_at),
                    created_at=_naive(item.created_at),
                    predecessor_key=item.predecessor_key,
                    ticket_digest=item.ticket_digest,
                    browser_session_digest=item.browser_session_digest,
                    last_error_code=item.last_error_code,
                    last_error_http_status=item.last_error_http_status,
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                row = session.scalar(
                    select(EventRow).where(EventRow.event_key == item.event_key).with_for_update()
                )
                if row is None:
                    raise
                if row.body_sha256 != item.body_sha256:
                    row.status = EventState.DEAD_LETTER.value
                    row.last_error_class = "EVENT_PAYLOAD_CONFLICT"
                    row.lease_owner = None
                    row.lease_expires_at = None
                    session.commit()
                    raise GatewayError(
                        "EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409
                    ) from None
                session.commit()
                return self._event(row)
            return item

    def enqueue_extension_event(self, item: OutboxEvent, *, ticket_digest: str) -> OutboxEvent:
        """Atomically validate an extension ticket and append its event.

        Ticket and launch rows are locked in the same InnoDB transaction as
        the outbox insert.  A release that wins the lock makes a new event
        fail closed, while an already durable event can still be replayed.
        The session-id scan rejects tunnel identifiers reused by another
        lease before any new row is inserted.
        """

        connection = self.engine.connect()
        session = self.sessions(bind=connection)
        try:
            lock_name = self._event_lock_name(item.guacamole_session_id)
            mysql_lock = connection.dialect.name == "mysql"
            acquired = (
                connection.scalar(
                    text("SELECT GET_LOCK(:lock_name, :lock_timeout)"),
                    {
                        "lock_name": lock_name,
                        "lock_timeout": self._event_lock_timeout_seconds,
                    },
                )
                if mysql_lock
                else 1
            )
            if acquired != 1:
                if mysql_lock:
                    connection.rollback()
                raise GatewayError(
                    "EVENT_LOCK_CONFLICT",
                    "Gateway event persistence is temporarily unavailable",
                    503,
                    diagnostic_reason="EVENT_LOCK_CONFLICT",
                    diagnostic_tunnel_hash=lock_name.rsplit(":", 1)[-1][:12],
                )
            if mysql_lock:
                # End the transaction opened by the scalar GET_LOCK call
                # before binding the ORM Session.  The named lock survives a
                # commit, while the Session must own a fresh transaction for
                # its insert/commit to be durable.
                connection.commit()
            same_id = session.scalar(
                select(EventRow).where(EventRow.event_id == item.event_id).with_for_update()
            )
            if same_id is not None:
                if same_id.event_key != item.event_key or same_id.body_sha256 != item.body_sha256:
                    raise GatewayError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
                return self._event(same_id)
            try:
                launch = session.scalar(
                    select(LaunchRow)
                    .where(LaunchRow.launch_reference == item.launch_reference)
                    .with_for_update()
                )
                ticket = session.scalar(
                    select(BrowserTicketRow)
                    .where(BrowserTicketRow.ticket_digest == ticket_digest)
                    .with_for_update()
                )
                browser = (
                    session.scalar(
                        select(BrowserSessionRow)
                        .where(BrowserSessionRow.id == ticket.session_id)
                        .with_for_update()
                    )
                    if ticket is not None
                    else None
                )
                row = session.scalar(
                    select(EventRow).where(EventRow.event_key == item.event_key).with_for_update()
                )
                durable_replay = row is not None and (
                    row.body_sha256 == item.body_sha256
                    or v1_event_replay_compatible(self._event(row), item)
                )
                if (
                    ticket is None
                    or launch is None
                    or browser is None
                    or ticket.launch_reference != item.launch_reference
                    or ticket.state not in {TicketState.CONSUMED.value, TicketState.REVOKED.value}
                    or launch.lease_id != item.lease_id
                    or browser.lease_id != item.lease_id
                    or browser.launch_reference != item.launch_reference
                    or item.browser_session_digest is None
                    or browser.session_digest != item.browser_session_digest
                    or (
                        not browser.active
                        and not (
                            (
                                item.event_type in {"connect", "disconnect"}
                                and (
                                    ticket.state == TicketState.REVOKED.value
                                    or launch.state == LaunchState.REVOKED.value
                                )
                            )
                            or durable_replay
                        )
                    )
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT",
                        "Guacamole session conflicts",
                        409,
                        diagnostic_reason="BROWSER_SESSION_CONTEXT_MISMATCH",
                        diagnostic_tunnel_hash=hashlib.sha256(
                            item.guacamole_session_id.encode("utf-8")
                        ).hexdigest()[:12],
                    )
                cross_lease = session.scalar(
                    select(EventRow)
                    .where(
                        EventRow.guacamole_session_id == item.guacamole_session_id,
                        EventRow.lease_id != item.lease_id,
                    )
                    .with_for_update()
                )
                if cross_lease is not None:
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT",
                        "Guacamole session conflicts",
                        409,
                        diagnostic_reason="CROSS_LEASE_TUNNEL",
                        diagnostic_tunnel_hash=hashlib.sha256(
                            item.guacamole_session_id.encode("utf-8")
                        ).hexdigest()[:12],
                    )
                if row is None and item.event_type == "disconnect" and item.launch_reference:
                    # Preserve exact replay for rows written before the
                    # launch-scoped key was introduced.  The row's persisted
                    # launch reference must still match; never guess from a
                    # lease/tunnel pair alone.
                    legacy_key = f"disconnect|{item.lease_id}|{item.guacamole_session_id}"
                    legacy = session.scalar(
                        select(EventRow).where(EventRow.event_key == legacy_key).with_for_update()
                    )
                    if legacy is not None and legacy.launch_reference == item.launch_reference:
                        row = legacy
                if row is not None:
                    if row.body_sha256 != item.body_sha256 and not v1_event_replay_compatible(
                        self._event(row), item
                    ):
                        row.status = EventState.DEAD_LETTER.value
                        row.last_error_class = "EVENT_PAYLOAD_CONFLICT"
                        row.lease_owner = None
                        row.lease_expires_at = None
                        session.commit()
                        raise GatewayError(
                            "EVENT_PAYLOAD_CONFLICT",
                            "Event payload conflicts",
                            409,
                            diagnostic_reason="EVENT_PAYLOAD_CONFLICT",
                            diagnostic_tunnel_hash=hashlib.sha256(
                                item.guacamole_session_id.encode("utf-8")
                            ).hexdigest()[:12],
                        )
                    return self._event(row)
                if item.event_type == "connect" and item.launch_reference:
                    terminal_disconnect = session.scalar(
                        select(EventRow.event_id)
                        .where(
                            EventRow.event_type == "disconnect",
                            EventRow.lease_id == item.lease_id,
                            EventRow.launch_reference == item.launch_reference,
                            EventRow.guacamole_session_id == item.guacamole_session_id,
                            EventRow.status == EventState.DELIVERED.value,
                        )
                        .limit(1)
                    )
                    if terminal_disconnect is not None:
                        raise GatewayError(
                            "GUACAMOLE_SESSION_CONFLICT",
                            "Guacamole session conflicts",
                            409,
                            diagnostic_reason="TERMINAL_DISCONNECT_ORDER",
                            diagnostic_tunnel_hash=hashlib.sha256(
                                item.guacamole_session_id.encode("utf-8")
                            ).hexdigest()[:12],
                        )
                if (
                    ticket.state == TicketState.REVOKED.value
                    or launch.state == LaunchState.REVOKED.value
                ):
                    predecessor = (
                        session.scalar(
                            select(EventRow)
                            .where(EventRow.event_key == item.predecessor_key)
                            .with_for_update()
                        )
                        if item.predecessor_key
                        else None
                    )
                    if item.event_type != "disconnect":
                        raise GatewayError(
                            "GUACAMOLE_SESSION_CONFLICT",
                            "Guacamole session conflicts",
                            409,
                            diagnostic_reason="REVOKED_EVENT_ORDER",
                            diagnostic_tunnel_hash=hashlib.sha256(
                                item.guacamole_session_id.encode("utf-8")
                            ).hexdigest()[:12],
                        )
                    if predecessor is None:
                        # The close may legitimately overtake a connect event
                        # that was never committed.  The atomic identity checks
                        # above prove this is the same revoked launch; clear
                        # the synthetic predecessor so the worker can deliver
                        # the positive close witness instead of waiting forever.
                        item.predecessor_key = None
                if item.event_type == "connect" and (
                    launch.state != LaunchState.ISSUED.value
                    or _aware(launch.expires_at) <= utcnow()
                ):
                    reason = (
                        "LAUNCH_NOT_ISSUED"
                        if launch.state != LaunchState.ISSUED.value
                        else "LAUNCH_EXPIRED"
                    )
                    raise GatewayError(
                        "GUACAMOLE_LAUNCH_EXPIRED",
                        "Guacamole launch has expired",
                        409,
                        diagnostic_reason=reason,
                        diagnostic_tunnel_hash=hashlib.sha256(
                            item.guacamole_session_id.encode("utf-8")
                        ).hexdigest()[:12],
                    )
                session.add(
                    EventRow(
                        event_id=item.event_id,
                        event_key=item.event_key,
                        event_type=item.event_type,
                        lease_id=item.lease_id,
                        launch_reference=item.launch_reference,
                        guacamole_session_id=item.guacamole_session_id,
                        body=canonical_json_text(item.body),
                        body_sha256=item.body_sha256,
                        status=item.status.value,
                        attempts=0,
                        next_attempt_at=_naive(item.next_attempt_at),
                        created_at=_naive(item.created_at),
                        predecessor_key=item.predecessor_key,
                        ticket_digest=item.ticket_digest,
                        browser_session_digest=item.browser_session_digest,
                        last_error_code=item.last_error_code,
                        last_error_http_status=item.last_error_http_status,
                    )
                )
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    row = session.scalar(
                        select(EventRow)
                        .where(EventRow.event_key == item.event_key)
                        .with_for_update()
                    )
                    if row is None:
                        raise
                    if row.body_sha256 != item.body_sha256:
                        row.status = EventState.DEAD_LETTER.value
                        row.last_error_class = "EVENT_PAYLOAD_CONFLICT"
                        row.lease_owner = None
                        row.lease_expires_at = None
                        session.commit()
                        raise GatewayError(
                            "EVENT_PAYLOAD_CONFLICT",
                            "Event payload conflicts",
                            409,
                            diagnostic_reason="EVENT_PAYLOAD_CONFLICT",
                            diagnostic_tunnel_hash=hashlib.sha256(
                                item.guacamole_session_id.encode("utf-8")
                            ).hexdigest()[:12],
                        ) from None
                    session.commit()
                    return self._event(row)
                return item
            finally:
                if mysql_lock and acquired == 1:
                    # Discard any uncommitted ORM work before releasing the
                    # session-scoped advisory lock.  The release itself is
                    # executed and committed on this same physical handle.
                    session.rollback()
                    connection.execute(
                        text("SELECT RELEASE_LOCK(:lock_name)"), {"lock_name": lock_name}
                    )
                    connection.commit()
        finally:
            session.close()
            connection.close()

    @staticmethod
    def _event(row: EventRow) -> OutboxEvent:
        return OutboxEvent(
            event_id=row.event_id,
            event_key=row.event_key,
            event_type=row.event_type,
            lease_id=row.lease_id,
            launch_reference=row.launch_reference,
            guacamole_session_id=row.guacamole_session_id,
            body=json.loads(row.body),
            body_sha256=row.body_sha256,
            status=EventState(row.status),
            attempts=row.attempts,
            next_attempt_at=_aware(row.next_attempt_at),
            lease_owner=row.lease_owner,
            lease_expires_at=_aware(row.lease_expires_at) if row.lease_expires_at else None,
            last_error_class=row.last_error_class,
            created_at=_aware(row.created_at),
            delivered_at=_aware(row.delivered_at) if row.delivered_at else None,
            predecessor_key=row.predecessor_key,
            ticket_digest=row.ticket_digest,
            browser_session_digest=row.browser_session_digest,
            last_error_code=row.last_error_code,
            last_error_http_status=row.last_error_http_status,
        )

    def _explicit_dead_letter_context_safe(
        self,
        session: Session,
        event: OutboxEvent,
        predecessor: OutboxEvent,
        *,
        now: datetime,
    ) -> bool:
        """Lock and recheck the revoked launch/ticket/session fence."""

        del predecessor
        launch = session.scalar(
            select(LaunchRow)
            .where(
                LaunchRow.launch_reference == event.launch_reference,
                LaunchRow.lease_id == event.lease_id,
            )
            .with_for_update()
        )
        if launch is None or launch.state != LaunchState.REVOKED.value:
            return False
        cross_lease = session.scalar(
            select(EventRow.event_id)
            .where(
                EventRow.guacamole_session_id == event.guacamole_session_id,
                EventRow.lease_id != event.lease_id,
            )
            .with_for_update()
        )
        if cross_lease is not None:
            return False
        if event.ticket_digest is None or event.browser_session_digest is None:
            return False
        sessions = session.scalars(
            select(BrowserSessionRow)
            .where(
                BrowserSessionRow.lease_id == event.lease_id,
                BrowserSessionRow.launch_reference == event.launch_reference,
            )
            .order_by(BrowserSessionRow.created_at, BrowserSessionRow.id)
            .with_for_update()
        ).all()
        tickets = session.scalars(
            select(BrowserTicketRow)
            .where(BrowserTicketRow.launch_reference == event.launch_reference)
            .order_by(BrowserTicketRow.expires_at, BrowserTicketRow.ticket_digest)
            .with_for_update()
        ).all()
        if not sessions or not tickets:
            return False
        session_by_id = {item.id: item for item in sessions}
        exact_ticket = next(
            (item for item in tickets if item.ticket_digest == event.ticket_digest), None
        )
        if exact_ticket is None or exact_ticket.state not in {
            TicketState.REVOKED.value,
            TicketState.EXPIRED.value,
        }:
            return False
        exact_session = session_by_id.get(exact_ticket.session_id)
        if (
            exact_session is None
            or exact_session.session_digest != event.browser_session_digest
            or (exact_session.active and _aware(exact_session.expires_at) > now)
        ):
            return False
        for ticket in tickets:
            if ticket.state not in {TicketState.REVOKED.value, TicketState.EXPIRED.value}:
                return False
            ticket_session = session_by_id.get(ticket.session_id)
            if ticket_session is None or (
                ticket_session.active and _aware(ticket_session.expires_at) > now
            ):
                return False
        return True

    def claim_event(
        self,
        *,
        owner: str,
        now: datetime,
        lease_seconds: int,
        deadline_seconds: int = 86400,
        max_attempts: int = 10,
    ) -> OutboxEvent | None:
        with self.sessions() as session:
            now_naive = _naive(now)
            deadline_at = now_naive - timedelta(seconds=deadline_seconds)
            unknown_result = or_(
                EventRow.last_error_class.in_(
                    ("EVENT_STATE_UNKNOWN", "COMMIT_RESULT_UNKNOWN")
                ),
                EventRow.last_error_code.in_(
                    ("EVENT_STATE_UNKNOWN", "COMMIT_RESULT_UNKNOWN")
                ),
                and_(
                    EventRow.event_type == "disconnect",
                    EventRow.last_error_code == DISCONNECT_REVOKE_PENDING,
                    EventRow.last_error_http_status == 409,
                ),
            )
            unknown_budget_exhausted = and_(
                unknown_result,
                or_(
                    EventRow.attempts >= max_attempts,
                    EventRow.created_at <= deadline_at,
                ),
            )
            expired_owner = and_(
                EventRow.status == EventState.IN_FLIGHT.value,
                EventRow.lease_expires_at.is_not(None),
                EventRow.lease_expires_at <= now_naive,
            )
            ready_or_retryable = and_(
                EventRow.status.in_((EventState.READY.value, EventState.RETRYABLE.value)),
                or_(
                    EventRow.next_attempt_at <= now_naive,
                    unknown_budget_exhausted,
                ),
            )
            candidates = session.scalars(
                select(EventRow)
                .where(or_(expired_owner, ready_or_retryable))
                .order_by(EventRow.created_at, EventRow.event_id)
                .with_for_update(skip_locked=True)
            ).all()
            for row in candidates:
                if row.status == EventState.IN_FLIGHT.value:
                    expired_at = row.lease_expires_at
                    if expired_at is None or expired_at > now_naive:
                        continue
                    unknown_code = _event_retry_review_code(
                        row.event_type, row.last_error_class, row.last_error_code,
                        row.last_error_http_status,
                    )
                    if _event_retry_budget_exhausted(
                        created_at=row.created_at,
                        attempts=row.attempts,
                        now=now,
                        deadline_seconds=deadline_seconds,
                        max_attempts=max_attempts,
                    ):
                        row.status = EventState.MANUAL_HOLD.value
                        row.last_error_class = "MANUAL_REVIEW_REQUIRED"
                        if unknown_code is None:
                            row.last_error_code = "COMMIT_RESULT_UNKNOWN"
                            row.last_error_http_status = None
                        else:
                            row.last_error_code = unknown_code
                        row.next_attempt_at = now_naive
                        row.lease_owner = None
                        row.lease_expires_at = None
                        continue
                    if unknown_code is None:
                        row.last_error_class = "COMMIT_RESULT_UNKNOWN"
                        row.last_error_code = "COMMIT_RESULT_UNKNOWN"
                        row.last_error_http_status = None
                    row.status = EventState.RETRYABLE.value
                    row.lease_owner = None
                    row.lease_expires_at = None
                elif row.status not in {
                    EventState.READY.value,
                    EventState.RETRYABLE.value,
                }:
                    continue
                unknown_code = _event_retry_review_code(
                    row.event_type, row.last_error_class, row.last_error_code,
                    row.last_error_http_status,
                )
                if unknown_code is not None and _event_retry_budget_exhausted(
                    created_at=row.created_at,
                    attempts=row.attempts,
                    now=now,
                    deadline_seconds=deadline_seconds,
                    max_attempts=max_attempts,
                ):
                    row.status = EventState.MANUAL_HOLD.value
                    row.last_error_class = "MANUAL_REVIEW_REQUIRED"
                    row.last_error_code = unknown_code
                    row.next_attempt_at = now_naive
                    row.lease_owner = None
                    row.lease_expires_at = None
                    continue
                if row.next_attempt_at > now_naive:
                    continue
                if row.predecessor_key and row.event_key.startswith(TRANSFER_EVENT_PREFIX):
                    # Bind a terminal to its accepted START without acquiring
                    # the launch lock after the outbox lock. Collaboration
                    # ingress/closure takes those locks in the opposite order.
                    start = session.execute(
                        select(EventRow.status, EventRow.last_error_code).where(
                            EventRow.event_key == row.predecessor_key
                        )
                    ).one_or_none()
                    if start is None or start.status != EventState.DELIVERED.value:
                        if start is not None and start_not_admitted(
                            start.status, start.last_error_code
                        ):
                            row.status = EventState.CANCELLED.value
                        continue
                elif row.predecessor_key:
                    ticket_digest: str | None = None
                    pending_identity: tuple[UUID, str, str | None] | None = None
                    predecessor_row: EventRow | None = None
                    if is_pending_connect_key(row.predecessor_key):
                        pending_identity = parse_pending_connect_key(
                            row.predecessor_key,
                            guacamole_session_id=row.guacamole_session_id,
                        )
                        if pending_identity is None:
                            predecessor = None
                        else:
                            pending_lease_id, session_id, ticket_digest = pending_identity
                            predecessor = session.scalar(
                                select(EventRow.status)
                                .where(
                                    EventRow.event_type == "connect",
                                    EventRow.lease_id == pending_lease_id,
                                    EventRow.guacamole_session_id == session_id,
                                    *(
                                        [EventRow.launch_reference == row.launch_reference]
                                        if row.launch_reference
                                        else []
                                    ),
                                )
                                .with_for_update()
                            )
                    else:
                        predecessor_row = session.scalar(
                            select(EventRow)
                            .where(EventRow.event_key == row.predecessor_key)
                            .with_for_update()
                        )
                        predecessor = (
                            predecessor_row.status if predecessor_row is not None else None
                        )
                    launch_revoked = (
                        session.scalar(
                            select(LaunchRow.state)
                            .where(
                                LaunchRow.launch_reference == row.launch_reference,
                                LaunchRow.lease_id == row.lease_id,
                            )
                            .with_for_update()
                        )
                        == LaunchState.REVOKED.value
                    )
                    ticket_revoked = False
                    if ticket_digest is not None:
                        ticket_revoked = (
                            session.scalar(
                                select(BrowserTicketRow.ticket_digest)
                                .join(
                                    BrowserSessionRow,
                                    BrowserSessionRow.id == BrowserTicketRow.session_id,
                                )
                                .where(
                                    BrowserTicketRow.ticket_digest == ticket_digest,
                                    BrowserTicketRow.launch_reference == row.launch_reference,
                                    BrowserTicketRow.state == TicketState.REVOKED.value,
                                    BrowserSessionRow.launch_reference == row.launch_reference,
                                    BrowserSessionRow.lease_id == row.lease_id,
                                )
                                .limit(1)
                                .with_for_update()
                            )
                            is not None
                        )
                    if (
                        predecessor is None
                        and row.event_type == "disconnect"
                        and is_pending_connect_key(row.predecessor_key)
                        and pending_identity is not None
                        and (launch_revoked or ticket_revoked)
                    ):
                        # The close was durably accepted before the lifecycle
                        # fence, and its asynchronous connect can no longer
                        # be accepted.
                        # Treat this already-authenticated terminal close as
                        # the minimum witness instead of waiting for a
                        # predecessor that cannot ever be delivered.
                        row.predecessor_key = None
                    elif predecessor != EventState.DELIVERED.value:
                        if predecessor_row is not None and (
                            explicit_dead_letter_predecessor_compatible(
                                self._event(predecessor_row), self._event(row)
                            )
                            and self._explicit_dead_letter_context_safe(
                                session,
                                self._event(row),
                                self._event(predecessor_row),
                                now=now,
                            )
                        ):
                            # Preserve the explicit DEAD_LETTER
                            # predecessor; only the authenticated
                            # disconnect is claimable.
                            pass
                        else:
                            if is_pending_connect_key(row.predecessor_key) and now - _aware(
                                row.created_at
                            ) >= timedelta(seconds=deadline_seconds):
                                row.status = EventState.DEAD_LETTER.value
                                row.last_error_class = "CONNECT_PREDECESSOR_EXPIRED"
                                row.last_error_code = "CONNECT_PREDECESSOR_EXPIRED"
                            continue
                row.status = EventState.IN_FLIGHT.value
                row.lease_owner = owner
                row.lease_expires_at = _naive(now + timedelta(seconds=lease_seconds))
                row.attempts += 1
                item = self._event(row)
                session.commit()
                return item
            session.commit()
            return None

    def _update_event(self, event_id: UUID, *, owner: str, values: dict[str, Any]) -> bool:
        with self.sessions() as session:
            updated = (
                session.query(EventRow)
                .filter(
                    EventRow.event_id == event_id,
                    EventRow.status == EventState.IN_FLIGHT.value,
                    EventRow.lease_owner == owner,
                )
                .update(cast(Any, values), synchronize_session=False)
            )
            session.commit()
            return bool(updated)

    def mark_delivered(
        self,
        event_id: UUID,
        *,
        now: datetime,
        owner: str,
        audit_only_reason: str | None = None,
    ) -> None:
        values: dict[str, Any] = {
            "status": EventState.DELIVERED.value,
            "delivered_at": _naive(now),
            "lease_owner": None,
            "lease_expires_at": None,
        }
        if audit_only_reason is not None:
            values.update(
                last_error_class=audit_only_reason,
                last_error_code=audit_only_reason,
                last_error_http_status=409,
            )
        self._update_event(event_id, owner=owner, values=values)

    def mark_retryable(
        self,
        event_id: UUID,
        *,
        now: datetime,
        next_attempt: datetime,
        error_class: str,
        owner: str,
        error_http_status: int | None = None,
    ) -> None:
        del now
        values: dict[str, Any] = {
            "status": EventState.RETRYABLE.value,
            "next_attempt_at": _naive(next_attempt),
            "last_error_class": error_class,
            "last_error_code": error_class,
            "lease_owner": None,
            "lease_expires_at": None,
        }
        if error_http_status is not None:
            values["last_error_http_status"] = error_http_status
        self._update_event(event_id, owner=owner, values=values)

    def mark_dead_letter(self, event_id: UUID, *, error_class: str, owner: str) -> bool:
        return self._update_event(
            event_id,
            owner=owner,
            values={
                "status": EventState.DEAD_LETTER.value,
                "last_error_class": error_class,
                "last_error_code": error_class,
                "lease_owner": None,
                "lease_expires_at": None,
            },
        )

    def mark_manual_hold(
        self,
        event_id: UUID,
        *,
        error_code: str,
        error_http_status: int | None,
        owner: str,
        now: datetime | None = None,
    ) -> bool:
        return self._update_event(
            event_id,
            owner=owner,
            values={
                "status": EventState.MANUAL_HOLD.value,
                "last_error_class": "MANUAL_REVIEW_REQUIRED",
                "last_error_code": error_code,
                "last_error_http_status": error_http_status,
                "next_attempt_at": _naive(now or utcnow()),
                "lease_owner": None,
                "lease_expires_at": None,
            },
        )

    def invalidate_connect_context(self, event: OutboxEvent) -> None:
        if event.event_type != "connect":
            return
        with self.sessions() as session:
            session.query(LaunchRow).filter(
                LaunchRow.launch_reference == event.launch_reference,
                LaunchRow.lease_id == event.lease_id,
            ).update({"state": LaunchState.REVOKED.value})
            session.query(BrowserSessionRow).filter(
                BrowserSessionRow.lease_id == event.lease_id,
                BrowserSessionRow.launch_reference == event.launch_reference,
            ).update({"active": 0})
            session.query(BrowserTicketRow).filter(
                BrowserTicketRow.launch_reference == event.launch_reference
            ).update({"state": TicketState.REVOKED.value})
            session.commit()
