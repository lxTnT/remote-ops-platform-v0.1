from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from uuid import UUID

from app.errors import GatewayError


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class LaunchState(str, Enum):
    ISSUED = "ISSUED"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"


class TicketState(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    CONSUMING = "CONSUMING"
    CONSUMED = "CONSUMED"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"


class EventState(str, Enum):
    READY = "READY"
    IN_FLIGHT = "IN_FLIGHT"
    RETRYABLE = "RETRYABLE"
    DELIVERED = "DELIVERED"
    DEAD_LETTER = "DEAD_LETTER"
    CANCELLED = "CANCELLED"


def pending_connect_key(
    lease_id: UUID,
    guacamole_session_id: str,
    *,
    ticket_digest: str | None = None,
) -> str:
    """Stable predecessor marker used when disconnect arrives first.

    New rows retain only a fixed-size digest of the tunnel identifier, so a
    long UTF-8 Guacamole session ID cannot overflow ``EventRow.predecessor_key``
    or change marker field boundaries.  The digest of the exact browser ticket
    is kept in this internal marker rather than the event body, so it survives
    an outbox restart without being sent to the control API.  Claimers must
    supply the event's persisted session ID to prove the digest before using
    the marker as a predecessor identity.
    """

    session_digest = hashlib.sha256(guacamole_session_id.encode("utf-8")).hexdigest()
    marker = f"connect-pending-v3|{lease_id}|session-sha256={session_digest}"
    return f"{marker}|ticket={ticket_digest}" if ticket_digest else marker


def parse_pending_connect_key(
    value: str,
    *,
    guacamole_session_id: str | None = None,
) -> tuple[UUID, str, str | None] | None:
    """Parse pending-connect markers with an exact session identity anchor.

    The v3 form stores only a SHA-256 session digest.  It is intentionally
    unusable without the event row's exact session ID; the caller must provide
    that ID so a digest cannot be substituted for an unrelated tunnel.

    Legacy rows are anchored against the complete persisted session string
    before an optional ticket suffix is considered.  This avoids interpreting
    a legitimate session ending in ``|ticket=<digest>`` as a ticket-bound
    marker.  Without an anchor, legacy rows containing a ticket-looking
    suffix fail closed because their identity cannot be proven.
    """

    if value.startswith("connect-pending-v3|"):
        parts = value.split("|", 3)
        if len(parts) not in {3, 4} or parts[0] != "connect-pending-v3":
            return None
        raw_session_digest = parts[2]
        prefix = "session-sha256="
        if not raw_session_digest.startswith(prefix):
            return None
        session_digest = raw_session_digest[len(prefix) :]
        if len(session_digest) != 64 or any(
            character not in "0123456789abcdef" for character in session_digest
        ):
            return None
        if guacamole_session_id is None or _session_digest(guacamole_session_id) != session_digest:
            return None
        ticket_digest = _parse_ticket_marker(parts[3] if len(parts) == 4 else None)
        if len(parts) == 4 and ticket_digest is None:
            return None
        session_id = guacamole_session_id
    elif value.startswith("connect-pending|"):
        parts = value.split("|", 2)
        if len(parts) != 3 or parts[0] != "connect-pending":
            return None
        session_id = parts[2]
        ticket_digest = None
    else:
        return None
    try:
        lease_id = UUID(parts[1])
    except (ValueError, IndexError):
        return None
    if value.startswith("connect-pending|"):
        assert session_id is not None
        if guacamole_session_id is not None:
            legacy_base = f"connect-pending|{lease_id}|{guacamole_session_id}"
            if value == legacy_base:
                return lease_id, guacamole_session_id, None
            ticket_prefix = f"{legacy_base}|"
            if not value.startswith(ticket_prefix):
                return None
            ticket_digest = _parse_ticket_marker(value[len(legacy_base) + 1 :])
            if ticket_digest is None:
                return None
            return lease_id, guacamole_session_id, ticket_digest
        if "|ticket=" in session_id:
            return None
    return lease_id, session_id, ticket_digest


def _parse_ticket_marker(value: str | None) -> str | None:
    if value is None or not value.startswith("ticket="):
        return None
    ticket_digest = value[len("ticket=") :]
    if len(ticket_digest) != 64 or any(
        character not in "0123456789abcdef" for character in ticket_digest
    ):
        return None
    return ticket_digest


def _session_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def is_pending_connect_key(value: str) -> bool:
    return value.startswith(("connect-pending|", "connect-pending-v3|"))


@dataclass
class LaunchRecord:
    launch_reference: str
    lease_id: UUID
    connection_id: str
    catalog_digest: str | None
    expires_at: datetime
    fingerprint: str
    state: LaunchState = LaunchState.ISSUED
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class BrowserSession:
    id: UUID
    lease_id: UUID
    launch_reference: str
    session_digest: str
    expires_at: datetime
    handoff_location: str | None = None
    active: bool = True
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class BrowserTicket:
    id: UUID
    session_id: UUID
    launch_reference: str
    ticket_digest: str
    attempt_id: UUID
    operation: str
    expires_at: datetime
    authorization_id: UUID | None = None
    state: TicketState = TicketState.READY
    handoff_location: str | None = None
    handoff_claim_expires_at: datetime | None = None


@dataclass
class ClaimRecord:
    authorization_id: UUID
    lease_id: UUID
    launch_reference: str
    attempt_id: UUID
    operation: str
    expires_at: datetime
    state: str = "AUTHORIZED"
    browser_session_digest: str | None = None


@dataclass
class OutboxEvent:
    event_id: UUID
    event_key: str
    event_type: str
    lease_id: UUID
    launch_reference: str
    guacamole_session_id: str
    body: dict[str, object]
    body_sha256: str
    status: EventState = EventState.READY
    attempts: int = 0
    next_attempt_at: datetime = field(default_factory=utcnow)
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    last_error_class: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    delivered_at: datetime | None = None
    predecessor_key: str | None = None


class MemoryStore:
    """Thread-safe deterministic store for contract tests only.

    Production uses ``SqlAlchemyStore``; this object intentionally avoids a
    SQLite compatibility layer so tests cannot be mistaken for runtime evidence.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.launches: dict[str, LaunchRecord] = {}
        self.sessions: dict[UUID, BrowserSession] = {}
        self.tickets: dict[str, BrowserTicket] = {}
        self.claims: dict[UUID, ClaimRecord] = {}
        self.claim_by_attempt: dict[tuple[str, UUID, str], UUID] = {}
        self.events: dict[str, OutboxEvent] = {}

    def issue_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        connection_id: str,
        catalog_digest: str | None,
        expires_at: datetime,
        fingerprint: str,
    ) -> LaunchRecord:
        with self.lock:
            existing = self.launches.get(launch_reference)
            if existing:
                if existing.state == LaunchState.REVOKED:
                    if existing.expires_at <= utcnow():
                        for session in self.sessions.values():
                            if session.launch_reference == launch_reference:
                                session.active = False
                        existing.lease_id = lease_id
                        existing.connection_id = connection_id
                        existing.catalog_digest = catalog_digest
                        existing.expires_at = expires_at
                        existing.fingerprint = fingerprint
                        existing.state = LaunchState.ISSUED
                        existing.created_at = utcnow()
                        return existing
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                if existing.state == LaunchState.ISSUED and existing.expires_at <= utcnow():
                    existing.state = LaunchState.EXPIRED
                    raise GatewayError(
                        "GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409
                    )
                if (
                    existing.lease_id != lease_id
                    or existing.connection_id != connection_id
                    or existing.catalog_digest != catalog_digest
                    or existing.expires_at != expires_at
                    or existing.fingerprint != fingerprint
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                return existing
            self.launches[launch_reference] = LaunchRecord(
                launch_reference=launch_reference,
                lease_id=lease_id,
                connection_id=connection_id,
                catalog_digest=catalog_digest,
                expires_at=expires_at,
                fingerprint=fingerprint,
            )
            return self.launches[launch_reference]

    def revoke_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        expires_at: datetime,
        reason: str = "LEASE_RELEASED",
    ) -> None:
        # The Gateway consumes the controlled reason at its HTTP boundary.  A
        # launch row only needs the terminal state; the API outbox remains the
        # durable source of the business release reason.
        del reason
        with self.lock:
            existing = self.launches.get(launch_reference)
            if existing is not None and existing.lease_id != lease_id:
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            if existing is None:
                existing = LaunchRecord(
                    launch_reference=launch_reference,
                    lease_id=lease_id,
                    connection_id="",
                    catalog_digest=None,
                    expires_at=expires_at,
                    fingerprint="",
                    state=LaunchState.REVOKED,
                )
                self.launches[launch_reference] = existing
            else:
                existing.state = LaunchState.REVOKED
                if existing.expires_at < expires_at:
                    existing.expires_at = expires_at
            for session in self.sessions.values():
                if session.launch_reference == launch_reference and session.lease_id == lease_id:
                    session.active = False
            for ticket in self.tickets.values():
                if ticket.launch_reference == launch_reference:
                    ticket.state = TicketState.REVOKED

    def get_launch(self, reference: str) -> LaunchRecord | None:
        return self.launches.get(reference)

    def get_session(self, session_id: UUID) -> BrowserSession | None:
        return self.sessions.get(session_id)

    def find_session_by_digest(self, session_digest: str) -> BrowserSession | None:
        return next(
            (item for item in self.sessions.values() if item.session_digest == session_digest), None
        )

    def find_ticket(self, ticket_digest: str) -> BrowserTicket | None:
        return self.tickets.get(ticket_digest)

    def find_ticket_by_attempt(self, attempt_id: UUID, operation: str) -> BrowserTicket | None:
        return next(
            (
                item
                for item in self.tickets.values()
                if item.attempt_id == attempt_id and item.operation == operation
            ),
            None,
        )

    def create_session(self, session: BrowserSession) -> None:
        with self.lock:
            existing = self.sessions.get(session.id)
            if existing is not None:
                if (
                    existing.session_digest != session.session_digest
                    or existing.lease_id != session.lease_id
                    or existing.launch_reference != session.launch_reference
                ):
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                return
            self.sessions[session.id] = session

    def create_session_and_ticket(self, session: BrowserSession, ticket: BrowserTicket) -> None:
        with self.lock:
            launch = self.launches.get(session.launch_reference)
            if (
                launch is None
                or launch.lease_id != session.lease_id
                or launch.state != LaunchState.ISSUED
                or launch.expires_at <= utcnow()
            ):
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            existing_session = self.sessions.get(session.id)
            if existing_session is not None and (
                existing_session.session_digest != session.session_digest
                or existing_session.lease_id != session.lease_id
                or existing_session.launch_reference != session.launch_reference
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            existing_ticket = self.tickets.get(ticket.ticket_digest)
            by_attempt = self.find_ticket_by_attempt(ticket.attempt_id, ticket.operation)
            if existing_ticket is None and by_attempt is not None:
                existing_ticket = by_attempt
            if existing_ticket is not None and (
                existing_ticket.session_id != ticket.session_id
                or existing_ticket.launch_reference != ticket.launch_reference
                or existing_ticket.authorization_id != ticket.authorization_id
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            if existing_session is None:
                self.sessions[session.id] = session
            if existing_ticket is None:
                self.tickets[ticket.ticket_digest] = ticket

    def create_ticket(self, ticket: BrowserTicket) -> None:
        with self.lock:
            self.tickets[ticket.ticket_digest] = ticket

    def revoke_ticket(self, ticket_digest: str) -> None:
        with self.lock:
            ticket = self.tickets.get(ticket_digest)
            if ticket:
                ticket.state = TicketState.REVOKED

    def set_session_handoff(self, session_id: UUID, location: str) -> None:
        with self.lock:
            session = self.sessions.get(session_id)
            if session:
                session.handoff_location = location

    def set_ticket_consumed(self, ticket_digest: str, location: str) -> bool:
        with self.lock:
            ticket = self.tickets.get(ticket_digest)
            if ticket and ticket.state == TicketState.CONSUMING:
                ticket.state = TicketState.CONSUMED
                ticket.handoff_location = location
                ticket.handoff_claim_expires_at = None
                session = self.sessions.get(ticket.session_id)
                if session:
                    session.handoff_location = location
                return True
            return False

    def set_ticket_ready(self, ticket_digest: str) -> bool:
        with self.lock:
            ticket = self.tickets.get(ticket_digest)
            if ticket is None:
                return False
            if ticket.state == TicketState.PENDING:
                ticket.state = TicketState.READY
                return True
            return ticket.state in {TicketState.READY, TicketState.CONSUMED}

    def claim_ticket_handoff(
        self, ticket_digest: str, *, now: datetime, lease_seconds: int
    ) -> BrowserTicket | None:
        with self.lock:
            ticket = self.tickets.get(ticket_digest)
            if ticket is None:
                return None
            if (
                ticket.state == TicketState.CONSUMING
                and ticket.handoff_claim_expires_at is not None
                and ticket.handoff_claim_expires_at <= now
            ):
                ticket.state = TicketState.READY
                ticket.handoff_claim_expires_at = None
            if ticket.state != TicketState.READY:
                return None
            ticket.state = TicketState.CONSUMING
            ticket.handoff_claim_expires_at = now + timedelta(seconds=lease_seconds)
            return ticket

    def release_ticket_handoff(self, ticket_digest: str) -> None:
        with self.lock:
            ticket = self.tickets.get(ticket_digest)
            if ticket and ticket.state == TicketState.CONSUMING:
                ticket.state = TicketState.READY
                ticket.handoff_claim_expires_at = None

    def deactivate_session(self, session_id: UUID) -> None:
        with self.lock:
            session = self.sessions.get(session_id)
            if session:
                session.active = False

    def reap_expired_unconnected_sessions(self, *, now: datetime, grace_seconds: int) -> int:
        """Deactivate expired browser sessions with no connect outbox fact.

        A consumed browser ticket is not proof that a Guacamole tunnel ever
        connected.  Reaping only sessions without a non-terminal connect event
        cleans failed handoffs while preserving sessions whose tunnel may still
        be alive beyond the short launch authorization TTL.
        """

        cutoff = now - timedelta(seconds=grace_seconds)
        terminal = {EventState.DEAD_LETTER, EventState.CANCELLED}
        changed = 0
        with self.lock:
            for session in self.sessions.values():
                if not session.active or session.expires_at > cutoff:
                    continue
                has_connect_fact = any(
                    event.event_type == "connect"
                    and event.lease_id == session.lease_id
                    and event.launch_reference == session.launch_reference
                    and event.status not in terminal
                    for event in self.events.values()
                )
                if has_connect_fact:
                    continue
                session.active = False
                changed += 1
        return changed

    def find_connect_event_key(
        self,
        *,
        lease_id: UUID,
        guacamole_session_id: str,
        launch_reference: str | None = None,
    ) -> str | None:
        return next(
            (
                item.event_key
                for item in self.events.values()
                if item.event_type == "connect"
                and item.lease_id == lease_id
                and item.guacamole_session_id == guacamole_session_id
                and (launch_reference is None or item.launch_reference == launch_reference)
            ),
            None,
        )

    def find_event(self, event_key: str) -> OutboxEvent | None:
        with self.lock:
            return self.events.get(event_key)

    def find_claim(
        self, launch_reference: str, attempt_id: UUID, operation: str
    ) -> ClaimRecord | None:
        claim_id = self.claim_by_attempt.get((launch_reference, attempt_id, operation))
        return self.claims.get(claim_id) if claim_id else None

    def find_claim_by_id(self, claim_id: UUID) -> ClaimRecord | None:
        return self.claims.get(claim_id)

    def create_claim(self, claim: ClaimRecord) -> None:
        with self.lock:
            key = (claim.launch_reference, claim.attempt_id, claim.operation)
            existing_id = self.claim_by_attempt.get(key)
            if existing_id and existing_id != claim.authorization_id:
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            self.claims[claim.authorization_id] = claim
            self.claim_by_attempt[key] = claim.authorization_id

    def commit_claim(self, claim_id: UUID, session_digest: str) -> None:
        with self.lock:
            claim = self.claims.get(claim_id)
            if claim is None:
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            if claim.state == "COMMITTED":
                if claim.browser_session_digest != session_digest:
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
                    )
                return
            if claim.state != "AUTHORIZED" or claim.expires_at <= utcnow():
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            claim.state = "COMMITTED"
            claim.browser_session_digest = session_digest

    def enqueue_event(self, event: OutboxEvent) -> OutboxEvent:
        with self.lock:
            existing = self.events.get(event.event_key)
            if existing:
                if existing.body_sha256 != event.body_sha256:
                    existing.status = EventState.DEAD_LETTER
                    existing.last_error_class = "EVENT_PAYLOAD_CONFLICT"
                    existing.lease_owner = None
                    existing.lease_expires_at = None
                    raise GatewayError(
                        "EVENT_PAYLOAD_CONFLICT",
                        "Event payload conflicts",
                        409,
                        diagnostic_reason="EVENT_PAYLOAD_CONFLICT",
                        diagnostic_tunnel_hash=hashlib.sha256(
                            event.guacamole_session_id.encode("utf-8")
                        ).hexdigest()[:12],
                    )
                return existing
            if event.event_type == "connect" and self._has_terminal_disconnect(event):
                raise GatewayError(
                    "GUACAMOLE_SESSION_CONFLICT",
                    "Guacamole session conflicts",
                    409,
                    diagnostic_reason="TERMINAL_DISCONNECT_ORDER",
                    diagnostic_tunnel_hash=hashlib.sha256(
                        event.guacamole_session_id.encode("utf-8")
                    ).hexdigest()[:12],
                )
            self.events[event.event_key] = event
            return event

    def enqueue_extension_event(self, event: OutboxEvent, *, ticket_digest: str) -> OutboxEvent:
        """Atomically validate the extension ticket and persist its event.

        The same lock covers ticket/launch revocation, cross-lease tunnel
        detection, and the event insert.  This prevents a revoked ticket or a
        tunnel identifier reused by another lease from slipping through the
        service's detached pre-checks.
        """

        with self.lock:
            ticket = self.tickets.get(ticket_digest)
            launch = self.launches.get(event.launch_reference)
            if (
                ticket is None
                or launch is None
                or ticket.launch_reference != event.launch_reference
                or ticket.state not in {TicketState.CONSUMED, TicketState.REVOKED}
                or launch.lease_id != event.lease_id
            ):
                raise GatewayError(
                    "GUACAMOLE_SESSION_CONFLICT",
                    "Guacamole session conflicts",
                    409,
                    diagnostic_reason="TICKET_CONTEXT_MISMATCH",
                    diagnostic_tunnel_hash=hashlib.sha256(
                        event.guacamole_session_id.encode("utf-8")
                    ).hexdigest()[:12],
                )
            if any(
                item.guacamole_session_id == event.guacamole_session_id
                and item.lease_id != event.lease_id
                for item in self.events.values()
            ):
                raise GatewayError(
                    "GUACAMOLE_SESSION_CONFLICT",
                    "Guacamole session conflicts",
                    409,
                    diagnostic_reason="CROSS_LEASE_TUNNEL",
                    diagnostic_tunnel_hash=hashlib.sha256(
                        event.guacamole_session_id.encode("utf-8")
                    ).hexdigest()[:12],
                )
            existing = self.events.get(event.event_key)
            if existing is None and event.event_type == "disconnect" and event.launch_reference:
                # Rows written by the pre-launch-scoped key remain replayable
                # after upgrade, but only when their persisted launch identity
                # proves they belong to this exact request.
                legacy_key = f"disconnect|{event.lease_id}|{event.guacamole_session_id}"
                legacy = self.events.get(legacy_key)
                if legacy is not None and legacy.launch_reference == event.launch_reference:
                    existing = legacy
            if existing is not None:
                if existing.body_sha256 != event.body_sha256:
                    existing.status = EventState.DEAD_LETTER
                    existing.last_error_class = "EVENT_PAYLOAD_CONFLICT"
                    existing.lease_owner = None
                    existing.lease_expires_at = None
                    raise GatewayError(
                        "EVENT_PAYLOAD_CONFLICT",
                        "Event payload conflicts",
                        409,
                        diagnostic_reason="EVENT_PAYLOAD_CONFLICT",
                        diagnostic_tunnel_hash=hashlib.sha256(
                            event.guacamole_session_id.encode("utf-8")
                        ).hexdigest()[:12],
                    )
                return existing
            if event.event_type == "connect" and self._has_terminal_disconnect(event):
                raise GatewayError(
                    "GUACAMOLE_SESSION_CONFLICT",
                    "Guacamole session conflicts",
                    409,
                    diagnostic_reason="TERMINAL_DISCONNECT_ORDER",
                    diagnostic_tunnel_hash=hashlib.sha256(
                        event.guacamole_session_id.encode("utf-8")
                    ).hexdigest()[:12],
                )
            if ticket.state == TicketState.REVOKED or launch.state == LaunchState.REVOKED:
                predecessor = (
                    self.events.get(event.predecessor_key) if event.predecessor_key else None
                )
                if event.event_type != "disconnect":
                    raise GatewayError(
                        "GUACAMOLE_SESSION_CONFLICT",
                        "Guacamole session conflicts",
                        409,
                        diagnostic_reason="REVOKED_EVENT_ORDER",
                        diagnostic_tunnel_hash=hashlib.sha256(
                            event.guacamole_session_id.encode("utf-8")
                        ).hexdigest()[:12],
                    )
                if predecessor is None:
                    # A revoked launch may close before its asynchronous
                    # connect event is durable.  The ticket/session/lease and
                    # tunnel checks above already prove the close identity;
                    # do not retain the synthetic predecessor marker, or the
                    # worker would wait forever for a connect that can no
                    # longer be accepted.
                    event.predecessor_key = None
            if event.event_type == "connect" and (
                launch.state != LaunchState.ISSUED or launch.expires_at <= utcnow()
            ):
                reason = (
                    "LAUNCH_NOT_ISSUED" if launch.state != LaunchState.ISSUED else "LAUNCH_EXPIRED"
                )
                raise GatewayError(
                    "GUACAMOLE_LAUNCH_EXPIRED",
                    "Guacamole launch has expired",
                    409,
                    diagnostic_reason=reason,
                    diagnostic_tunnel_hash=hashlib.sha256(
                        event.guacamole_session_id.encode("utf-8")
                    ).hexdigest()[:12],
                )
            self.events[event.event_key] = event
            return event

    def claim_event(
        self,
        *,
        owner: str,
        now: datetime,
        lease_seconds: int,
        deadline_seconds: int = 86400,
    ) -> OutboxEvent | None:
        with self.lock:
            for event in sorted(self.events.values(), key=lambda value: value.created_at):
                if (
                    event.status == EventState.IN_FLIGHT
                    and event.lease_expires_at
                    and event.lease_expires_at <= now
                ):
                    event.status = EventState.RETRYABLE
                    event.lease_owner = None
                    event.lease_expires_at = None
                if (
                    event.status not in {EventState.READY, EventState.RETRYABLE}
                    or event.next_attempt_at > now
                ):
                    continue
                if event.predecessor_key:
                    if is_pending_connect_key(event.predecessor_key):
                        pending_identity = parse_pending_connect_key(
                            event.predecessor_key,
                            guacamole_session_id=event.guacamole_session_id,
                        )
                        predecessor: OutboxEvent | None = None
                        if pending_identity is not None:
                            pending_lease_id, session_id, ticket_digest = pending_identity
                            predecessor = next(
                                (
                                    item
                                    for item in self.events.values()
                                    if item.event_type == "connect"
                                    and item.lease_id == pending_lease_id
                                    and (
                                        not event.launch_reference
                                        or item.launch_reference == event.launch_reference
                                    )
                                    and item.guacamole_session_id == session_id
                                ),
                                None,
                            )
                        else:
                            ticket_digest = None
                        launch = self.launches.get(event.launch_reference)
                        launch_revoked = (
                            launch is not None
                            and launch.lease_id == event.lease_id
                            and launch.state == LaunchState.REVOKED
                        )
                        ticket_revoked = self._has_revoked_ticket_for_event(
                            event, ticket_digest=ticket_digest
                        )
                        if (
                            predecessor is None
                            and event.event_type == "disconnect"
                            and pending_identity is not None
                            and (launch_revoked or ticket_revoked)
                        ):
                            # The close was durably accepted before the
                            # lifecycle fence, but its asynchronous connect
                            # can no longer be accepted.  The previously
                            # validated terminal close is its own minimum
                            # witness and must not wait for a predecessor that
                            # cannot ever be delivered.
                            event.predecessor_key = None
                        elif predecessor is None or predecessor.status != EventState.DELIVERED:
                            if now - event.created_at >= timedelta(seconds=deadline_seconds):
                                event.status = EventState.DEAD_LETTER
                                event.last_error_class = "CONNECT_PREDECESSOR_EXPIRED"
                            continue
                    else:
                        predecessor = self.events.get(event.predecessor_key)
                        if predecessor is None or predecessor.status != EventState.DELIVERED:
                            continue
                event.status = EventState.IN_FLIGHT
                event.lease_owner = owner
                event.lease_expires_at = now + timedelta(seconds=lease_seconds)
                event.attempts += 1
                return event
            return None

    def mark_delivered(self, event_id: UUID, *, now: datetime, owner: str) -> None:
        with self.lock:
            event = next((item for item in self.events.values() if item.event_id == event_id), None)
            if event and event.status == EventState.IN_FLIGHT and event.lease_owner == owner:
                event.status = EventState.DELIVERED
                event.delivered_at = now
                event.lease_owner = None
                event.lease_expires_at = None

    def mark_retryable(
        self,
        event_id: UUID,
        *,
        now: datetime,
        next_attempt: datetime,
        error_class: str,
        owner: str,
    ) -> None:
        with self.lock:
            event = next((item for item in self.events.values() if item.event_id == event_id), None)
            if event and event.status == EventState.IN_FLIGHT and event.lease_owner == owner:
                event.status = EventState.RETRYABLE
                event.next_attempt_at = next_attempt
                event.last_error_class = error_class
                event.lease_owner = None
                event.lease_expires_at = None

    def mark_dead_letter(self, event_id: UUID, *, error_class: str, owner: str) -> bool:
        with self.lock:
            event = next((item for item in self.events.values() if item.event_id == event_id), None)
            if event and event.status == EventState.IN_FLIGHT and event.lease_owner == owner:
                event.status = EventState.DEAD_LETTER
                event.last_error_class = error_class
                event.lease_owner = None
                event.lease_expires_at = None
                return True
            return False

    def invalidate_connect_context(self, event: OutboxEvent) -> None:
        if event.event_type != "connect":
            return
        with self.lock:
            launch = self.launches.get(event.launch_reference)
            if launch is not None and launch.lease_id == event.lease_id:
                launch.state = LaunchState.REVOKED
            for session in self.sessions.values():
                if (
                    session.lease_id == event.lease_id
                    and session.launch_reference == event.launch_reference
                ):
                    session.active = False
            for ticket in self.tickets.values():
                if ticket.launch_reference == event.launch_reference:
                    ticket.state = TicketState.REVOKED

    def all_events(self) -> Iterable[OutboxEvent]:
        return tuple(self.events.values())

    def _has_revoked_ticket_for_event(
        self, event: OutboxEvent, *, ticket_digest: str | None
    ) -> bool:
        """Return whether the exact ticket bound to the event is revoked."""

        if ticket_digest is None:
            return False
        ticket = self.tickets.get(ticket_digest)
        if ticket is None or ticket.state != TicketState.REVOKED:
            return False
        session = self.sessions.get(ticket.session_id)
        return bool(
            ticket.launch_reference == event.launch_reference
            and session is not None
            and session.launch_reference == event.launch_reference
            and session.lease_id == event.lease_id
        )

    def _has_terminal_disconnect(self, event: OutboxEvent) -> bool:
        """Return whether this exact launch already closed this tunnel."""

        return bool(event.launch_reference) and any(
            item.event_type == "disconnect"
            and item.lease_id == event.lease_id
            and item.launch_reference == event.launch_reference
            and item.guacamole_session_id == event.guacamole_session_id
            and item.predecessor_key is None
            and item.status == EventState.DELIVERED
            for item in self.events.values()
        )
