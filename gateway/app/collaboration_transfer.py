"""Durable transfer events bound to one observed Guacamole transport."""

from __future__ import annotations

import json
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.canonical import canonical_json_text
from app.errors import GatewayError
from app.models import CollaborationRow, CollaborationTransportRow, EventRow, LaunchRow
from app.schemas import ExtensionTransferEventRequest
from app.security import digest
from app.store import EventState, utcnow

TRANSFER_EVENT_PREFIX = "transfer-v2|"
START_REJECTED = "COLLABORATION_TRANSFER_START_REJECTED"
START_PRESENT = "COLLABORATION_TRANSFER_START_PRESENT"


def start_not_admitted(status: str, error_code: str | None) -> bool:
    return status == EventState.CANCELLED.value or (
        status == EventState.DEAD_LETTER.value and error_code == START_REJECTED
    )


def _prefix(transport_id: UUID) -> str:
    return f"{TRANSFER_EVENT_PREFIX}{transport_id}|"


def _key(transport_id: UUID, transfer_id: str, *, start: bool) -> str:
    phase = "STARTED" if start else "TERMINAL"
    return f"{_prefix(transport_id)}{transfer_id}|{phase}"


def _event(session: Session, key: str) -> EventRow | None:
    return session.scalar(select(EventRow).where(EventRow.event_key == key).with_for_update())


def _append_event(
    session: Session,
    *,
    key: str,
    lease_id: UUID,
    launch_reference: str,
    transport: CollaborationTransportRow,
    body: dict[str, object],
    predecessor: EventRow | None = None,
) -> EventRow:
    canonical = canonical_json_text(body)
    now = utcnow().replace(tzinfo=None)
    row = EventRow(
        event_id=uuid4(),
        event_key=key,
        event_type="transfer",
        lease_id=lease_id,
        launch_reference=launch_reference,
        guacamole_session_id=str(transport.id),
        body=canonical,
        body_sha256=digest(canonical),
        status=EventState.READY.value,
        attempts=0,
        next_attempt_at=now,
        created_at=now,
        predecessor_key=predecessor.event_key if predecessor else None,
        ticket_digest=transport.browser_ticket_digest,
        browser_session_digest=transport.browser_session_digest,
    )
    session.add(row)
    session.flush()
    return row


def transfer_body(
    launch: LaunchRow,
    collaboration: CollaborationRow | None,
    transport: CollaborationTransportRow,
    payload: ExtensionTransferEventRequest,
) -> dict[str, object]:
    body = payload.model_dump(
        mode="json", exclude={"browser_ticket", "browser_session", "collaboration_runtime_id"}
    )
    body.update(
        lease_id=str(launch.lease_id),
        launch_reference=launch.launch_reference,
        guacamole_session_id=str(transport.id),
    )
    if transport.source == "member" and collaboration is not None:
        body["guacamole_session_id"] = str(collaboration.original_tunnel_id)
        body["collaboration"] = {
            "id": str(collaboration.id),
            "actor": transport.actor,
            "epoch": transport.epoch,
            "transport_id": str(transport.id),
        }
    return body


def transfer_replay(
    session: Session,
    transport_id: UUID,
    transfer_id: str,
    status: str,
    body: dict[str, object],
) -> EventRow | None:
    key = _key(transport_id, transfer_id, start=status == "STARTED")
    row = _event(session, key)
    if row is not None and row.body_sha256 != digest(canonical_json_text(body)):
        raise GatewayError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
    if row is not None and status == "STARTED" and row.last_error_code == START_PRESENT:
        # Audit presence settles delivery but cannot admit file bytes.
        raise GatewayError(START_PRESENT, "Transfer start is no longer admissible", 409)
    return row


def append_transfer_event(
    session: Session,
    launch: LaunchRow,
    transport: CollaborationTransportRow,
    payload: ExtensionTransferEventRequest,
    body: dict[str, object],
) -> EventRow:
    start = payload.status == "STARTED"
    predecessor = None
    if not start:
        predecessor = _event(session, _key(transport.id, payload.transfer_id, start=True))
        if predecessor is None:
            raise GatewayError("TRANSFER_START_NOT_FOUND", "Transfer start was not observed", 409)
        if start_not_admitted(predecessor.status, predecessor.last_error_code):
            raise GatewayError(
                "TRANSFER_START_NOT_ADMITTED", "Transfer start was not admitted", 409
            )
        original = json.loads(predecessor.body)
        immutable_keys = ("direction", "extension", "file_name_digest", "collaboration")
        if any(original.get(key) != body.get(key) for key in immutable_keys):
            raise GatewayError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
    return _append_event(
        session,
        key=_key(transport.id, payload.transfer_id, start=start),
        lease_id=launch.lease_id,
        launch_reference=launch.launch_reference,
        transport=transport,
        body=body,
        predecessor=predecessor,
    )


def settle_closed_transfers(session: Session, transport: CollaborationTransportRow) -> bool:
    """Cancel only unfinished starts after positive closure, then await audit delivery."""
    if not transport.writable and not (transport.source == "member" and transport.actor == "guest"):
        return True
    events = session.scalars(
        select(EventRow)
        .where(EventRow.event_key.startswith(_prefix(transport.id)))
        .with_for_update()
    ).all()
    terminals = {row.predecessor_key: row for row in events if row.predecessor_key is not None}
    drained = True
    for start in events:
        if not start.event_key.endswith("|STARTED"):
            continue
        terminal = terminals.get(start.event_key)
        if start.status == EventState.READY.value and start.attempts == 0:
            # We hold the event row through commit. No worker has called the app.
            start.status = EventState.CANCELLED.value
        if start_not_admitted(start.status, start.last_error_code):
            if terminal is not None and terminal.status == EventState.READY.value:
                terminal.status = EventState.CANCELLED.value
            continue
        if start.status != EventState.DELIVERED.value:
            drained = False
            continue
        if terminal is None:
            body = json.loads(start.body)
            body.update(
                status="CANCELLED", byte_count=0, reason_code="COLLABORATION_TRANSPORT_CLOSED"
            )
            terminal = _append_event(
                session,
                key=_key(transport.id, body["transfer_id"], start=False),
                lease_id=start.lease_id,
                launch_reference=start.launch_reference,
                transport=transport,
                body=body,
                predecessor=start,
            )
        if terminal.status != EventState.DELIVERED.value:
            drained = False
    return drained
