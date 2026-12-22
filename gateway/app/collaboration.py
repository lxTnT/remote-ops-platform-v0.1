from __future__ import annotations

import logging
import math
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic
from typing import Protocol, cast
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.canonical import canonical_json_text
from app.collaboration_schemas import (
    Actor,
    CollaborationAdmission,
    CollaborationAuthorization,
    CollaborationClosed,
    CollaborationCommand,
    CollaborationCookies,
    CollaborationHandoff,
    CollaborationOperation,
    CollaborationOwnerTimeout,
    CollaborationPoll,
    CollaborationReceipt,
    CollaborationRedeem,
    CollaborationReserve,
    CollaborationReserved,
    CollaborationSnapshot,
    OrdinaryEnd,
    OrdinaryOpen,
)
from app.collaboration_transfer import (
    append_transfer_event,
    settle_closed_transfers,
    transfer_body,
    transfer_replay,
)
from app.config import Settings
from app.errors import GatewayError
from app.models import (
    BrowserSessionRow,
    BrowserTicketRow,
    CollaborationOperationRow,
    CollaborationRow,
    CollaborationTransportRow,
    EventRow,
    LaunchRow,
)
from app.schemas import ExtensionTransferEventRequest, ExtensionTransferStatusRequest
from app.security import derived_opaque, digest
from app.sql_store import SqlAlchemyStore
from app.store import EventState, LaunchState, OutboxEvent, TicketState, utcnow

_TERMINAL = frozenset({"closed", "never_opened"})
_POSSIBLE = frozenset({"reserved", "open"})
_PRE_SOCKET = frozenset({"ready", "handed_off", "redeemed"})
_NO_AUTH = CollaborationAuthorization(
    owner_valid=False,
    guest_valid=False,
    owner_max_age_ms=0,
    guest_max_age_ms=0,
)
_GRANT_TTL = timedelta(seconds=30)


class CollaborationControl(Protocol):
    def collaboration_authorization(
        self, *, collaboration_id: UUID, lease_id: UUID, launch_reference: str
    ) -> CollaborationAuthorization: ...

    def collaboration_closed(self, payload: CollaborationClosed) -> None: ...

    def collaboration_guest_joined(
        self, *, collaboration_id: UUID, lease_id: UUID, launch_reference: str,
        original_tunnel_id: UUID, epoch: int,
    ) -> None: ...

    def collaboration_owner_timeout(self, payload: CollaborationOwnerTimeout) -> None: ...


def _conflict(code: str = "COLLABORATION_CONFLICT") -> GatewayError:
    return GatewayError(code, "Collaboration context conflicts", 409)


def _now() -> datetime:
    return utcnow().replace(tzinfo=None)


def _discount_authorization(
    authorization: CollaborationAuthorization, started_at: float
) -> CollaborationAuthorization:
    elapsed_ms = math.ceil((monotonic() - started_at) * 1000)
    owner_ms = (
        max(0, authorization.owner_max_age_ms - elapsed_ms) if authorization.owner_valid else 0
    )
    guest_ms = (
        max(0, authorization.guest_max_age_ms - elapsed_ms)
        if owner_ms and authorization.guest_valid
        else 0
    )
    return CollaborationAuthorization(
        owner_valid=bool(owner_ms),
        guest_valid=bool(guest_ms),
        owner_max_age_ms=owner_ms,
        guest_max_age_ms=guest_ms,
    )


def _locked_launch(session: Session, reference: str) -> LaunchRow | None:
    return session.scalar(
        select(LaunchRow).where(LaunchRow.launch_reference == reference).with_for_update()
    )


def locked_collaboration(session: Session, launch_reference: str) -> CollaborationRow | None:
    return session.scalar(
        select(CollaborationRow)
        .where(CollaborationRow.launch_reference == launch_reference)
        .with_for_update()
    )


def _transports(session: Session, launch_reference: str) -> list[CollaborationTransportRow]:
    return list(
        session.scalars(
            select(CollaborationTransportRow)
            .where(CollaborationTransportRow.launch_reference == launch_reference)
            .with_for_update()
        )
    )


def _snapshot(row: CollaborationRow, grant_id: UUID | None = None) -> CollaborationSnapshot:
    owner_timed_out = row.state == "unknown" and row.command_kind == "owner_timeout"
    return CollaborationSnapshot.model_validate(
        {
            "state": row.state,
            "epoch": row.epoch,
            "revision": row.revision,
            "writer": row.writer,
            "grant_reference": grant_id,
            "stop_generation": row.stop_generation,
            "stop_operation_id": row.command_id if row.stop_generation is not None else None,
            "runtime_generation": row.runtime_id if row.witness_id or owner_timed_out else None,
            "witness_id": row.witness_id,
            "owner_timed_out": owner_timed_out,
        }
    )


def _connected(session: Session, original: CollaborationTransportRow, lease_id: UUID) -> bool:
    qualified = f"{lease_id}|{original.launch_reference}|{original.id}"
    events = list(
        session.scalars(
            select(EventRow)
            .where(
                EventRow.event_key.in_(
                    (
                        f"connect|{qualified}",
                        f"disconnect|{qualified}",
                        f"disconnect|{lease_id}|{original.id}",
                    )
                )
            )
            .with_for_update()
        )
    )
    return any(
        event.event_type == "connect"
        and event.status == EventState.DELIVERED.value
        and event.ticket_digest == original.browser_ticket_digest
        and event.browser_session_digest == original.browser_session_digest
        for event in events
    ) and not any(
        event.event_type == "disconnect" and event.launch_reference == original.launch_reference
        for event in events
    )


class CollaborationCoordinator:
    """Serialize admission, writer changes and closure on the parent launch.

    No database transaction crosses the network. Extensions report local
    socket facts under a process-generation binding; a lost process leaves
    reservations outstanding until closure can actually be witnessed.
    """

    def __init__(self, settings: Settings, store: SqlAlchemyStore, control: CollaborationControl):
        self.settings = settings
        self.store = store
        self.control = control
        self._timeout_cursor: UUID | None = None
        self._presence_lock = Lock()
        self._presence: OrderedDict[UUID, tuple[float, CollaborationPoll]] = OrderedDict()

    def _display_presence(self, row: CollaborationRow, result: CollaborationSnapshot) -> None:
        if row.state != "active":
            return
        with self._presence_lock:
            sample = self._presence.get(row.id)
        if sample is None:
            return
        observed_at, poll = sample
        age = monotonic() - observed_at
        if (
            not 0 <= age < 8
            or poll.runtime_id != row.runtime_id
            or poll.original_tunnel_id != row.original_tunnel_id
            or poll.presence_epoch != row.epoch
        ):
            return
        if poll.presence == "away" and row.writer is None and poll.owner_remaining_ms is not None:
            result.presence = "away"
            result.owner_remaining_ms = max(0, poll.owner_remaining_ms - math.ceil(age * 1000))
        elif row.writer == "owner" and poll.presence in {"owner", "both"}:
            result.presence = "owner" if row.guest_departed else poll.presence

    def _enabled(self) -> bool:
        return (
            self.settings.collaboration_enabled
            and self.settings.browser_cookie_secure
            and self.settings.browser_transport_mode == "https"
        )

    def _require_enabled(self) -> None:
        if not self._enabled():
            raise GatewayError("COLLABORATION_DISABLED", "Collaboration is disabled", 503)

    def _opaque(self, label: str) -> str:
        return derived_opaque(self.settings.gateway_key.get_secret_value(), label)

    @staticmethod
    def _bound(row: CollaborationRow, request: CollaborationOperation) -> None:
        if (
            row.id != request.collaboration_id
            or row.lease_id != request.lease_id
            or row.original_tunnel_id != request.original_tunnel_id
        ):
            raise _conflict()

    @staticmethod
    def _transfer_context(
        session: Session,
        transport_id: UUID,
        runtime_id: UUID,
        browser_ticket: str,
        browser_session: str,
    ) -> tuple[LaunchRow, CollaborationRow | None, CollaborationTransportRow]:
        reference = session.scalar(
            select(CollaborationTransportRow.launch_reference).where(
                CollaborationTransportRow.id == transport_id
            )
        )
        launch = _locked_launch(session, reference) if reference is not None else None
        if launch is None or not launch.collaboration_tracking:
            raise _conflict("COLLABORATION_TRANSFER_CONTEXT_INVALID")
        row = locked_collaboration(session, launch.launch_reference)
        transport = session.get(CollaborationTransportRow, transport_id, with_for_update=True)
        if (
            transport is None
            or transport.launch_reference != launch.launch_reference
            or transport.runtime_id != runtime_id
            or transport.source not in {"ordinary", "member"}
            or transport.browser_ticket_digest != digest(browser_ticket)
            or transport.browser_session_digest != digest(browser_session)
            or transport.collaboration_id != (row.id if row else None)
            or (row is not None and row.runtime_id != runtime_id)
        ):
            raise _conflict("COLLABORATION_TRANSFER_CONTEXT_INVALID")
        return launch, row, transport

    def _require_transfer_writer(
        self,
        session: Session,
        launch: LaunchRow,
        row: CollaborationRow | None,
        transport: CollaborationTransportRow,
    ) -> None:
        # Shared-input guests have an independent file channel, never the
        # legacy exclusive writer role. Only their opened reservation qualifies.
        if transport.actor == "guest":
            if (
                not self._enabled()
                or launch.state != LaunchState.ISSUED.value
                or row is None
                or row.state != "active"
                or row.selected_writer != "owner"
                or row.writer != "owner"
                or row.guest_departed
                or transport.source != "member"
                or transport.writable
                or transport.state != "open"
                or transport.epoch != row.epoch
            ):
                raise _conflict("COLLABORATION_TRANSFER_NOT_WRITER")
            return
        if (
            launch.state != LaunchState.ISSUED.value
            or transport.actor != "owner"
            or not transport.writable
            or transport.state not in _POSSIBLE
        ):
            raise _conflict("COLLABORATION_TRANSFER_NOT_WRITER")
        if row is not None:
            writer_unchanged = row.state == "active" or (
                row.state == "switching" and row.command_kind == "leave"
            )
            preparing_original = row.state == "preparing" and row.original_tunnel_id == transport.id
            if not self._enabled() or (
                not preparing_original
                and not (
                    writer_unchanged
                    and row.writer == transport.actor
                    and row.selected_writer == transport.actor
                    and (transport.actor != "guest" or not row.guest_departed)
                )
            ):
                raise _conflict("COLLABORATION_TRANSFER_NOT_WRITER")
        if transport.source == "member":
            if row is None or transport.epoch != row.epoch or transport.state != "open":
                raise _conflict("COLLABORATION_TRANSFER_NOT_WRITER")
        else:
            self._require_live_ordinary_writer(session, launch, transport)

    @staticmethod
    def _require_live_ordinary_writer(
        session: Session, launch: LaunchRow, transport: CollaborationTransportRow
    ) -> None:
        ticket = session.get(
            BrowserTicketRow, transport.browser_ticket_digest, with_for_update=True
        )
        browser = (
            session.get(BrowserSessionRow, ticket.session_id, with_for_update=True)
            if ticket is not None
            else None
        )
        if (
            ticket is None
            or ticket.state != TicketState.CONSUMED.value
            or ticket.launch_reference != launch.launch_reference
            or browser is None
            or browser.session_digest != transport.browser_session_digest
            or not browser.active
            or browser.expires_at <= _now()
        ):
            raise _conflict("COLLABORATION_TRANSFER_NOT_WRITER")
        if not _connected(session, transport, launch.lease_id):
            raise GatewayError(
                "COLLABORATION_TRANSFER_AWAITING_CONNECT",
                "Collaboration transfer requires an observed connection",
                503,
            )

    def transfer_event(self, payload: ExtensionTransferEventRequest) -> OutboxEvent:
        try:
            transport_id = UUID(payload.guacamole_session_id)
        except ValueError as error:
            raise _conflict("COLLABORATION_TRANSFER_CONTEXT_INVALID") from error
        runtime_id = payload.collaboration_runtime_id
        if runtime_id is None:
            raise _conflict("COLLABORATION_TRANSFER_CONTEXT_INVALID")
        binding = transport_id, runtime_id, payload.browser_ticket, payload.browser_session
        with self.store.sessions.begin() as session:
            launch, row, transport = self._transfer_context(session, *binding)
            body = transfer_body(launch, row, transport, payload)
            replay = transfer_replay(
                session, transport.id, payload.transfer_id, payload.status, body
            )
            if payload.status != "STARTED":
                return self.store._event(
                    replay or append_transfer_event(session, launch, transport, payload, body)
                )
            self._require_transfer_writer(session, launch, row, transport)
            if row is None:
                return self.store._event(
                    replay or append_transfer_event(session, launch, transport, payload, body)
                )
        # Do not hold SQL locks while asking the application about session
        # authorization. Reacquire the launch lock to fence control changes.
        authorization = self._authorization(row)
        checked_at = monotonic()
        with self.store.sessions.begin() as session:
            launch, current, transport = self._transfer_context(session, *binding)
            body = transfer_body(launch, current, transport, payload)
            replay = transfer_replay(
                session, transport.id, payload.transfer_id, payload.status, body
            )
            self._require_transfer_writer(session, launch, current, transport)
            authorization = _discount_authorization(authorization, checked_at)
            if (
                current is None
                or current.id != row.id
                or not authorization.owner_valid
                or (transport.actor == "guest" and not authorization.guest_valid)
            ):
                raise _conflict("COLLABORATION_AUTHORIZATION_EXPIRED")
            return self.store._event(
                replay or append_transfer_event(session, launch, transport, payload, body)
            )

    def transfer_status_scope(self, request: ExtensionTransferStatusRequest) -> tuple[UUID, str]:
        if request.guacamole_session_id is None or request.collaboration_runtime_id is None:
            raise _conflict("COLLABORATION_TRANSFER_CONTEXT_INVALID")
        with self.store.sessions.begin() as session:
            launch, row, transport = self._transfer_context(
                session,
                request.guacamole_session_id,
                request.collaboration_runtime_id,
                request.browser_ticket,
                request.browser_session,
            )
            self._require_transfer_writer(session, launch, row, transport)
            return launch.lease_id, launch.launch_reference

    def operation(self, request: CollaborationOperation) -> CollaborationSnapshot:
        if request.kind == "control":
            raise _conflict("COLLABORATION_CONTROL_RETIRED")
        if request.kind not in {"stop", "inspect", "leave"}:
            self._require_enabled()
        if request.kind in {"prepare", "stop"} and request.actor != "owner":
            raise _conflict()
        if request.kind == "leave" and request.actor != "guest":
            raise _conflict()
        if request.kind == "stop" and request.stop_generation is None:
            raise _conflict()

        fingerprint = digest(canonical_json_text(request.model_dump(mode="json")))
        with self.store.sessions.begin() as session:
            launch = _locked_launch(session, request.launch_reference)
            if launch is None or launch.lease_id != request.lease_id:
                raise _conflict()
            row = locked_collaboration(session, launch.launch_reference)
            if row is not None:
                self._bound(row, request)
            if request.kind == "inspect":
                if row is None:
                    return CollaborationSnapshot(state="unknown", epoch=0)
                previous = session.get(
                    CollaborationOperationRow, request.operation_id, with_for_update=True
                )
                observed = previous is not None and previous.collaboration_id == row.id
                phase = (row.state, row.epoch)
                self._advance_closed(session, row)
                if phase != (row.state, row.epoch):
                    row.revision += 1
                result = _snapshot(row, previous.grant_id if observed and previous else None)
                result.operation_observed = observed
                self._display_presence(row, result)
            else:
                if row is None:
                    row = self._new_parent(session, launch, request)
                previous = session.get(
                    CollaborationOperationRow, request.operation_id, with_for_update=True
                )
                if previous is not None:
                    if previous.collaboration_id != row.id or previous.fingerprint != fingerprint:
                        raise _conflict("COLLABORATION_IDEMPOTENCY_CONFLICT")
                    return CollaborationSnapshot.model_validate_json(previous.result)
                command_epoch = row.epoch
                grant_id = self._apply(session, launch, row, request)
                row.revision += 1
                result = _snapshot(row, grant_id)
                result.operation_observed = True
                session.add(
                    CollaborationOperationRow(
                        id=request.operation_id,
                        collaboration_id=row.id,
                        fingerprint=fingerprint,
                        kind=request.kind,
                        grant_id=grant_id,
                        command_epoch=command_epoch,
                        close_transport_ids=(
                            row.close_transport_ids
                            if row.command_id == request.operation_id
                            else ""
                        ),
                        stop_generation=request.stop_generation,
                        result=result.model_dump_json(),
                    )
                )
        if result.witness_id:
            self._deliver_witness(request.collaboration_id)
        return result

    def _new_parent(
        self, session: Session, launch: LaunchRow, request: CollaborationOperation
    ) -> CollaborationRow:
        if request.kind not in {"prepare", "stop"}:
            raise _conflict()
        if not launch.collaboration_tracking:
            raise _conflict("COLLABORATION_LAUNCH_NOT_ELIGIBLE")
        transports = _transports(session, launch.launch_reference)
        original = next(
            (item for item in transports if item.id == request.original_tunnel_id), None
        )
        if request.kind == "prepare" and (
            launch.state != LaunchState.ISSUED.value
            or original is None
            or original.source != "ordinary"
            or original.runtime_id is None
            or original.state not in _POSSIBLE
            or any(item.id != original.id and item.state in _POSSIBLE for item in transports)
            or not _connected(session, original, launch.lease_id)
        ):
            raise _conflict("COLLABORATION_ORIGINAL_NOT_OPEN")
        row = CollaborationRow(
            id=request.collaboration_id,
            lease_id=launch.lease_id,
            launch_reference=launch.launch_reference,
            original_tunnel_id=request.original_tunnel_id,
            runtime_id=original.runtime_id if original else None,
            state="preparing",
            epoch=1,
            revision=0,
        )
        session.add(row)
        if original is not None:
            original.collaboration_id = row.id
        return row

    def _apply(
        self,
        session: Session,
        launch: LaunchRow,
        row: CollaborationRow,
        request: CollaborationOperation,
    ) -> UUID | None:
        if request.kind == "prepare":
            if row.state != "preparing" or row.command_id is not None:
                raise _conflict()
            row.command_id, row.command_kind = request.operation_id, "prepare"
            row.anchor_id = uuid4()
            session.add(
                CollaborationTransportRow(
                    id=row.anchor_id,
                    launch_reference=row.launch_reference,
                    collaboration_id=row.id,
                    runtime_id=row.runtime_id,
                    epoch=row.epoch,
                    actor="anchor",
                    writable=0,
                    state="reserved",
                    source="anchor",
                )
            )
            return None
        if request.kind == "stop":
            if row.stop_generation is not None:
                raise _conflict("COLLABORATION_STOP_ALREADY_BOUND")
            row.stop_generation = request.stop_generation
            row.state = "stopping"
            row.writer = row.selected_writer = None
            transports = _transports(session, row.launch_reference)
            self._freeze(row, request, transports)
            # Even a STOP received before PREPARE carries the exact ordinary
            # tunnel. An unknown ordinary socket cannot be assumed closed.
            original_known = any(item.id == row.original_tunnel_id for item in transports)
            if not original_known:
                row.close_transport_ids = ",".join(
                    filter(None, (row.close_transport_ids, str(row.original_tunnel_id)))
                )
            self._advance_closed(session, row)
            return None
        if request.kind == "leave":
            if row.state not in {"preparing", "active", "switching", "unknown"}:
                raise _conflict()
            transports = _transports(session, row.launch_reference)
            self._leave(session, row, request, transports)
            return None
        if launch.state != LaunchState.ISSUED.value or row.state != "active":
            raise _conflict()
        if request.expected_epoch is not None and request.expected_epoch != row.epoch:
            raise _conflict("COLLABORATION_STALE_EPOCH")
        transports = _transports(session, row.launch_reference)
        if request.kind == "grant":
            return self._grant(session, row, request.actor, transports)
        raise _conflict()

    def _leave(
        self,
        session: Session,
        row: CollaborationRow,
        request: CollaborationOperation,
        transports: list[CollaborationTransportRow],
    ) -> None:
        if row.guest_departed:
            raise _conflict()
        row.guest_departed = 1
        if row.selected_writer == "guest":
            row.writer = row.selected_writer = None
        guest_transports = [item for item in transports if item.actor == "guest"]
        if row.state == "active":
            row.state = "switching"
            self._freeze(row, request, guest_transports)
            self._advance_closed(session, row)
        else:
            # Keep any existing control command and its closing set intact.
            # The departure bit also revokes the guest on every runtime poll.
            for item in guest_transports:
                if item.state in _PRE_SOCKET:
                    item.state = "never_opened"

    @staticmethod
    def _grant(
        session: Session,
        row: CollaborationRow,
        actor: Actor,
        transports: list[CollaborationTransportRow],
    ) -> UUID:
        if (
            row.runtime_id is None
            or row.selected_writer != "owner"
            or (actor == "guest" and (row.guest_departed or row.writer != "owner"))
        ):
            raise _conflict()
        now = _now()
        for item in transports:
            if item.source == "anchor" or item.actor != actor:
                continue
            if item.state in _PRE_SOCKET and item.expires_at and item.expires_at <= now:
                item.state = "never_opened"
            if item.state not in _TERMINAL:
                raise _conflict("COLLABORATION_MEMBER_TRANSPORT_BUSY")
            if not settle_closed_transfers(session, item):
                raise GatewayError(
                    "COLLABORATION_TRANSFER_DRAIN_PENDING", "File transfer is settling", 503
                )
        reservation_id = uuid4()
        session.add(
            CollaborationTransportRow(
                id=reservation_id,
                launch_reference=row.launch_reference,
                collaboration_id=row.id,
                runtime_id=row.runtime_id,
                epoch=row.epoch,
                actor=actor,
                writable=int(actor == "owner"),
                state="ready",
                source="member",
                expires_at=now + _GRANT_TTL,
            )
        )
        return reservation_id

    @staticmethod
    def _freeze(
        row: CollaborationRow,
        request: CollaborationOperation,
        transports: list[CollaborationTransportRow],
    ) -> None:
        row.command_id, row.command_kind, row.command_target = (
            request.operation_id,
            request.kind,
            request.target,
        )
        row.close_transport_ids = ",".join(
            sorted(str(item.id) for item in transports if item.state in _POSSIBLE)
        )
        for item in transports:
            if item.state in _PRE_SOCKET:
                item.state = "never_opened"

    @staticmethod
    def _advance_closed(session: Session, row: CollaborationRow) -> None:
        if row.state == "closed" or row.command_kind not in {"control", "leave", "stop"}:
            return
        if row.command_kind != "stop" and row.state != "switching":
            return
        ids = {UUID(value) for value in row.close_transport_ids.split(",") if value}
        drained = True
        for item in _transports(session, row.launch_reference):
            if item.id in ids:
                if item.state not in _TERMINAL:
                    drained = False
                    ids.remove(item.id)
                    continue
                ids.remove(item.id)
            if item.state in _TERMINAL and (
                item.epoch == row.epoch or (row.epoch == 1 and item.id == row.original_tunnel_id)
            ):
                drained = settle_closed_transfers(session, item) and drained
        if ids or not drained:
            return
        if row.command_kind == "stop":
            if row.runtime_id is not None and row.desktop_retired:
                row.state = "closed"
                row.witness_id = uuid4()
        else:
            if row.command_kind == "control":
                row.epoch += 1
                if row.command_target != "guest" or not row.guest_departed:
                    row.selected_writer = row.command_target
                for item in _transports(session, row.launch_reference):
                    if item.state in _PRE_SOCKET:
                        item.state = "never_opened"
            row.state = "active"
            row.command_id = row.command_kind = row.command_target = None
            row.close_transport_ids = ""

    def poll(self, request: CollaborationPoll) -> CollaborationCommand:
        observed_at = monotonic()
        snapshot = self._poll_view(request)
        if snapshot is None:
            return CollaborationCommand(**_NO_AUTH.model_dump())
        if snapshot.witness_id:
            self._deliver_witness(snapshot.id)
        authorization = _NO_AUTH
        if snapshot.state not in {"stopping", "closed", "unknown"} and self._enabled():
            authorization = self._authorization(snapshot)
        # Reload under lock after the API call so a concurrent stop cannot
        # yield a previous admission command or an obsolete epoch.
        check_started_at = monotonic()
        row = self._poll_view(request)
        if row is None:
            return CollaborationCommand(**_NO_AUTH.model_dump())
        if row.state in {"stopping", "closed", "unknown"} or not self._enabled():
            authorization = _NO_AUTH
        else:
            authorization = _discount_authorization(authorization, check_started_at)
        if row.guest_departed or (row.state == "active" and row.writer != "owner"):
            authorization = authorization.model_copy(
                update={"guest_valid": False, "guest_max_age_ms": 0}
            )
        if request.presence and row.epoch == request.presence_epoch and row.state == "active":
            with self._presence_lock:
                previous = self._presence.get(row.id)
                if previous is None or observed_at > previous[0]:
                    self._presence[row.id] = observed_at, request
                    self._presence.move_to_end(row.id)
                    if len(self._presence) > 1024:
                        self._presence.popitem(last=False)
        return CollaborationCommand.model_validate(
            {
                **authorization.model_dump(),
                "collaboration_id": row.id,
                "command_id": row.command_id,
                "epoch": row.epoch,
                "kind": (
                    "finished" if row.state == "closed"
                    else "none" if row.command_kind == "owner_timeout"
                    else row.command_kind or "none"
                ),
                "stop_generation": row.stop_generation,
                "close_transport_ids": row.close_transport_ids,
                "anchor_id": row.anchor_id,
                "original_tunnel_id": row.original_tunnel_id,
            }
        )

    def _poll_view(self, request: CollaborationPoll) -> CollaborationRow | None:
        with self.store.sessions() as session:
            return session.scalar(
                select(CollaborationRow).where(
                    CollaborationRow.original_tunnel_id == request.original_tunnel_id,
                    CollaborationRow.runtime_id == request.runtime_id,
                )
            )

    def _authorization(self, row: CollaborationRow) -> CollaborationAuthorization:
        start = monotonic()
        result = self.control.collaboration_authorization(
            collaboration_id=row.id,
            lease_id=row.lease_id,
            launch_reference=row.launch_reference,
        )
        return _discount_authorization(result, start)

    def replay_owner_timeout(self) -> None:
        candidate = select(CollaborationRow).where(
            CollaborationRow.state == "unknown",
            CollaborationRow.command_kind == "owner_timeout",
            CollaborationRow.runtime_id.is_not(None),
        )
        if self._timeout_cursor is not None:
            candidate = candidate.where(CollaborationRow.id > self._timeout_cursor)
        with self.store.sessions() as session:
            row = session.scalar(candidate.order_by(CollaborationRow.id).limit(1))
            if row is None or row.runtime_id is None:
                self._timeout_cursor = None
                return
            self._timeout_cursor = row.id
            receipt = CollaborationReceipt(
                collaboration_id=row.id,
                runtime_id=row.runtime_id,
                transport_id=row.original_tunnel_id,
                kind="owner_timeout",
                epoch=row.epoch,
            )
        self._owner_timeout(receipt)

    def _owner_timeout(self, request: CollaborationReceipt) -> None:
        with self.store.sessions.begin() as session:
            row, launch = self._parent_for_id(session, request.collaboration_id)
            if (
                request.command_id is not None
                or request.stop_generation is not None
                or request.runtime_id != row.runtime_id
                or request.transport_id != row.original_tunnel_id
                or request.epoch != row.epoch
                or row.lease_id != launch.lease_id
            ):
                raise _conflict()
            if row.state in {"stopping", "closed"}:
                return
            owners = [
                item for item in _transports(session, row.launch_reference)
                if item.actor == "owner"
            ]
            if (
                row.state not in {"active", "switching", "unknown"}
                or row.writer is not None
                or not any(
                    item.id == row.original_tunnel_id and item.state == "closed"
                    for item in owners
                )
                or any(
                    item.state in _POSSIBLE or item.runtime_id != request.runtime_id
                    or item.collaboration_id != row.id
                    for item in owners
                )
            ):
                raise _conflict()
            if row.command_kind != "owner_timeout":
                row.state = "unknown"
                row.command_kind = "owner_timeout"
                row.command_id = row.command_target = None
                row.close_transport_ids = ""
                row.revision += 1
            payload = CollaborationOwnerTimeout(
                collaboration_id=row.id,
                lease_id=row.lease_id,
                launch_reference=row.launch_reference,
                original_tunnel_id=row.original_tunnel_id,
                runtime_generation=request.runtime_id,
                epoch=row.epoch,
            )
        self.control.collaboration_owner_timeout(payload)

    def receipt(self, request: CollaborationReceipt) -> None:
        guest_joined = False
        if request.kind == "owner_timeout":
            self._owner_timeout(request)
            return
        with self.store.sessions.begin() as session:
            row, _ = self._parent_for_id(session, request.collaboration_id)
            if row.runtime_id != request.runtime_id:
                raise _conflict()
            transport = session.get(
                CollaborationTransportRow, request.transport_id, with_for_update=True
            )
            if transport is None or transport.collaboration_id != row.id:
                raise _conflict()
            if transport.runtime_id != request.runtime_id:
                raise _conflict()
            command_matches = (
                request.command_id is not None
                and request.command_id == row.command_id
                and request.epoch == row.epoch
                and request.stop_generation == row.stop_generation
            )
            audit_drained = True
            previous_state = (row.state, row.writer, row.epoch, transport.state)
            if request.kind == "promoted":
                self._promote(session, row, transport, request, command_matches)
            elif request.kind == "original_closed":
                if transport.id != row.original_tunnel_id:
                    raise _conflict()
                replay = (
                    transport.state == "closed"
                    and transport.close_command_id is not None
                    and transport.close_command_id == request.command_id
                    and transport.close_epoch == request.epoch
                    and request.stop_generation is None
                )
                if not replay:
                    if not (command_matches and row.command_kind == "prepare"):
                        raise _conflict()
                    transport.state = "closed"
                    transport.close_command_id = request.command_id
                    transport.close_epoch = request.epoch
                    row.state = "unknown"
                    row.command_kind = None
                audit_drained = settle_closed_transfers(session, transport)
            elif request.kind == "opened":
                self._opened(row, transport, request)
                guest_joined = transport.actor == "guest" and previous_state[3] == "reserved"
            elif request.kind == "desktop_retired":
                if not (
                    command_matches
                    and row.command_kind == "stop"
                    and transport.id == row.original_tunnel_id
                    and row.stop_generation is not None
                ):
                    raise _conflict()
                row.desktop_retired = 1
                self._advance_closed(session, row)
            else:
                self._closed(session, row, transport, request, command_matches)
                audit_drained = settle_closed_transfers(session, transport)
                self._advance_closed(session, row)
            if previous_state != (row.state, row.writer, row.epoch, transport.state):
                row.revision += 1
            has_witness = row.witness_id is not None
        if guest_joined:
            try:
                self.control.collaboration_guest_joined(
                    collaboration_id=row.id,
                    lease_id=row.lease_id,
                    launch_reference=row.launch_reference,
                    original_tunnel_id=row.original_tunnel_id,
                    epoch=row.epoch,
                )
            except GatewayError:
                logging.getLogger(__name__).warning("COLLABORATION_JOIN_AUDIT_UNCONFIRMED")
        if has_witness:
            self._deliver_witness(request.collaboration_id)
        if not audit_drained:
            raise GatewayError(
                "COLLABORATION_TRANSFER_DRAIN_PENDING", "File transfer is settling", 503
            )

    @staticmethod
    def _promote(
        session: Session,
        row: CollaborationRow,
        anchor: CollaborationTransportRow,
        request: CollaborationReceipt,
        command_matches: bool,
    ) -> None:
        if anchor.id != row.anchor_id or anchor.source != "anchor":
            raise _conflict()
        if row.state in {"active", "switching"} and anchor.state == "open":
            previous = session.get(CollaborationOperationRow, request.command_id)
            if (
                previous is not None
                and previous.kind == "prepare"
                and previous.collaboration_id == row.id
                and request.epoch == anchor.epoch
                and request.stop_generation is None
            ):
                return
            raise _conflict()
        original = session.get(
            CollaborationTransportRow, row.original_tunnel_id, with_for_update=True
        )
        if (
            not command_matches
            or row.state != "preparing"
            or row.command_kind != "prepare"
            or anchor.state != "reserved"
            or original is None
            or original.state not in _POSSIBLE
            or not _connected(session, original, row.lease_id)
        ):
            raise _conflict("COLLABORATION_ORIGINAL_NOT_OPEN")
        original.state = anchor.state = "open"
        row.state = "active"
        row.writer = row.selected_writer = "owner"
        row.command_id = row.command_kind = None

    @staticmethod
    def _opened(
        row: CollaborationRow, transport: CollaborationTransportRow, request: CollaborationReceipt
    ) -> None:
        if (
            transport.source != "member"
            or (transport.actor == "guest" and transport.writable)
            or (transport.actor == "guest" and (row.guest_departed or row.writer != "owner"))
            or request.epoch != transport.epoch
            or request.command_id is not None
            or request.stop_generation is not None
        ):
            raise _conflict()
        if transport.state == "open":
            return
        if transport.state != "reserved" or row.state != "active" or row.epoch != request.epoch:
            # The socket may have opened while the coordinator was freezing.
            # Its already-persisted reservation remains in the closing set.
            raise _conflict("COLLABORATION_STALE_RESERVATION")
        if transport.writable and row.selected_writer != transport.actor:
            raise _conflict()
        transport.state = "open"
        if transport.writable:
            row.writer = transport.actor

    @staticmethod
    def _closed(
        session: Session,
        row: CollaborationRow,
        transport: CollaborationTransportRow,
        request: CollaborationReceipt,
        command_matches: bool,
    ) -> None:
        if request.command_id is not None and not command_matches:
            previous = session.get(CollaborationOperationRow, request.command_id)
            if (
                transport.state not in _TERMINAL
                or previous is None
                or previous.collaboration_id != row.id
                or previous.command_epoch != request.epoch
                or previous.stop_generation != request.stop_generation
                or str(transport.id) not in previous.close_transport_ids.split(",")
            ):
                raise _conflict()
        if command_matches and str(transport.id) not in row.close_transport_ids.split(","):
            raise _conflict()
        if request.command_id is None and (
            request.epoch != transport.epoch or request.stop_generation is not None
        ):
            raise _conflict()
        if transport.state in _TERMINAL:
            if transport.state != request.kind:
                raise _conflict()
            return
        if transport.state not in _POSSIBLE or (
            transport.state == "open" and request.kind == "never_opened"
        ):
            raise _conflict()
        transport.state = request.kind
        transport.close_command_id = request.command_id
        transport.close_epoch = request.epoch
        transport.close_stop_generation = request.stop_generation
        if transport.writable and row.writer == transport.actor:
            row.writer = None
        if transport.source == "anchor" and row.state in {"preparing", "active", "switching"}:
            row.state = "unknown"
            row.writer = row.selected_writer = None
            row.command_kind = None

    def _deliver_witness(self, collaboration_id: UUID) -> None:
        with self.store.sessions() as session:
            row = session.get(CollaborationRow, collaboration_id)
            if (
                row is None
                or row.witness_delivered
                or row.state != "closed"
                or row.witness_id is None
                or row.stop_generation is None
                or row.command_id is None
                or row.runtime_id is None
            ):
                return
            payload = CollaborationClosed(
                collaboration_id=row.id,
                lease_id=row.lease_id,
                launch_reference=row.launch_reference,
                original_tunnel_id=row.original_tunnel_id,
                stop_generation=row.stop_generation,
                operation_id=row.command_id,
                runtime_generation=row.runtime_id,
                witness_id=row.witness_id,
            )
        try:
            self.control.collaboration_closed(payload)
        except GatewayError:
            # A persisted witness can be replayed after transport failure or
            # read back by the business release reconciler after a restart.
            return
        with self.store.sessions.begin() as session:
            row, _ = self._parent_for_id(session, collaboration_id)
            if row.witness_id == payload.witness_id:
                row.witness_delivered = 1

    @staticmethod
    def _parent_for_id(
        session: Session, collaboration_id: UUID
    ) -> tuple[CollaborationRow, LaunchRow]:
        reference = session.scalar(
            select(CollaborationRow.launch_reference).where(CollaborationRow.id == collaboration_id)
        )
        launch = _locked_launch(session, reference) if reference is not None else None
        if launch is None:
            raise _conflict()
        row = locked_collaboration(session, launch.launch_reference)
        if row is None or row.id != collaboration_id:
            raise _conflict()
        return row, launch

    @staticmethod
    def _ordinary_binding(
        session: Session, request: OrdinaryOpen
    ) -> tuple[BrowserTicketRow, BrowserSessionRow]:
        ticket = session.get(BrowserTicketRow, digest(request.browser_ticket))
        browser = session.get(BrowserSessionRow, ticket.session_id) if ticket is not None else None
        if (
            ticket is None
            or browser is None
            or browser.session_digest != digest(request.browser_session)
        ):
            raise _conflict()
        return ticket, browser

    def ordinary_open(self, request: OrdinaryOpen) -> None:
        with self.store.sessions.begin() as session:
            ticket, browser = self._ordinary_binding(session, request)
            launch = _locked_launch(session, ticket.launch_reference)
            # Re-read after waiting for the same launch lock as revoke.
            session.refresh(ticket, with_for_update=True)
            session.refresh(browser, with_for_update=True)
            if (
                launch is None
                or launch.lease_id != browser.lease_id
                or launch.state != LaunchState.ISSUED.value
                or not launch.collaboration_tracking
                or launch.expires_at <= _now()
                or ticket.expires_at <= _now()
                or not browser.active
                or ticket.state != TicketState.CONSUMED.value
                or locked_collaboration(session, launch.launch_reference) is not None
            ):
                raise _conflict()
            if any(
                item.state in _POSSIBLE
                or (item.state in _TERMINAL and not settle_closed_transfers(session, item))
                for item in _transports(session, launch.launch_reference)
            ):
                raise _conflict("COLLABORATION_ORDINARY_TRANSPORT_BUSY")
            session.add(
                CollaborationTransportRow(
                    id=request.transport_id,
                    launch_reference=launch.launch_reference,
                    runtime_id=request.runtime_id,
                    epoch=0,
                    actor="owner",
                    writable=1,
                    state="reserved",
                    source="ordinary",
                    browser_session_digest=browser.session_digest,
                    browser_ticket_digest=ticket.ticket_digest,
                )
            )

    def ordinary_end(self, request: OrdinaryEnd) -> None:
        with self.store.sessions.begin() as session:
            ticket, browser = self._ordinary_binding(session, request)
            launch = _locked_launch(session, ticket.launch_reference)
            if launch is None:
                raise _conflict()
            row = locked_collaboration(session, launch.launch_reference)
            transport = session.get(
                CollaborationTransportRow, request.transport_id, with_for_update=True
            )
            if (
                transport is None
                or transport.source != "ordinary"
                or transport.launch_reference != launch.launch_reference
                or transport.runtime_id != request.runtime_id
                or transport.browser_session_digest != browser.session_digest
                or transport.browser_ticket_digest != ticket.ticket_digest
            ):
                raise _conflict()
            if transport.state != request.kind:
                if transport.state != "reserved":
                    raise _conflict()
                transport.state = request.kind
                transport.close_epoch = transport.epoch
                if row is not None:
                    row.revision += 1
                    if row.state == "preparing":
                        row.state = "unknown"
                        row.command_kind = None
            audit_drained = settle_closed_transfers(session, transport)
            if row is not None and row.state == "stopping":
                self._advance_closed(session, row)
        if row is not None and row.witness_id is not None:
            self._deliver_witness(row.id)
        if not audit_drained:
            raise GatewayError(
                "COLLABORATION_TRANSFER_DRAIN_PENDING", "File transfer is settling", 503
            )

    def guard_legacy_browser(self, browser_cookie: str | None, *, reconnect: bool = False) -> None:
        if not browser_cookie:
            return
        browser_digest = digest(browser_cookie)
        with self.store.sessions() as session:
            # An active collab cookie cannot be overwritten by the ordinary
            # browser redeem or reconnect path. Expired inactive grants do not
            # have authority to block an ordinary session.
            transports = session.scalars(
                select(CollaborationTransportRow).where(
                    CollaborationTransportRow.browser_session_digest == browser_digest,
                    CollaborationTransportRow.source == "member",
                    CollaborationTransportRow.state.in_(tuple(_POSSIBLE | _PRE_SOCKET)),
                )
            )
            if any(
                item.state in _POSSIBLE or (item.expires_at and item.expires_at > _now())
                for item in transports
            ):
                raise _conflict("COLLABORATION_BROWSER_CONFLICT")
            if reconnect:
                legacy_binding = session.scalar(
                    select(CollaborationRow.id)
                    .join(
                        BrowserSessionRow,
                        BrowserSessionRow.launch_reference == CollaborationRow.launch_reference,
                    )
                    .where(BrowserSessionRow.session_digest == browser_digest)
                )
                if legacy_binding is not None:
                    raise _conflict("COLLABORATION_LEGACY_LAUNCH_FROZEN")

    def guard_legacy_launch(self, launch_reference: str) -> None:
        with self.store.sessions() as session:
            exists = session.scalar(
                select(CollaborationRow.id).where(
                    CollaborationRow.launch_reference == launch_reference,
                )
            )
            if exists is not None:
                raise _conflict("COLLABORATION_LEGACY_LAUNCH_FROZEN")

    @staticmethod
    def _reservation(
        session: Session, reservation_id: UUID
    ) -> tuple[CollaborationTransportRow, CollaborationRow, LaunchRow]:
        collaboration_id = session.scalar(
            select(CollaborationTransportRow.collaboration_id).where(
                CollaborationTransportRow.id == reservation_id,
                CollaborationTransportRow.source == "member",
            )
        )
        if collaboration_id is None:
            raise _conflict()
        row, launch = CollaborationCoordinator._parent_for_id(session, collaboration_id)
        reservation = session.get(CollaborationTransportRow, reservation_id, with_for_update=True)
        if (
            reservation is None
            or row.state != "active"
            or reservation.epoch != row.epoch
            or reservation.runtime_id != row.runtime_id
            or reservation.expires_at is None
            or reservation.expires_at <= _now()
            or launch.state != LaunchState.ISSUED.value
            or row.selected_writer != "owner"
            or (reservation.actor == "guest" and (row.guest_departed or row.writer != "owner"))
            or bool(reservation.writable) != (reservation.actor == "owner")
        ):
            raise _conflict("COLLABORATION_STALE_RESERVATION")
        return reservation, row, launch

    @staticmethod
    def _read_member(session: Session, reservation_id: UUID) -> tuple[CollaborationRow, Actor]:
        grant = session.get(CollaborationTransportRow, reservation_id)
        if grant is None or grant.source != "member" or grant.collaboration_id is None:
            raise _conflict()
        row = session.get(CollaborationRow, grant.collaboration_id)
        if row is None:
            raise _conflict()
        return row, cast(Actor, grant.actor)

    def _check_member_authorization(self, reservation_id: UUID) -> CollaborationAuthorization:
        with self.store.sessions() as session:
            row, actor = self._read_member(session, reservation_id)
        authorization = self._authorization(row)
        if not authorization.owner_valid or (actor == "guest" and not authorization.guest_valid):
            raise _conflict("COLLABORATION_AUTHORIZATION_EXPIRED")
        return authorization

    def browser_handoff(self, request: CollaborationHandoff) -> CollaborationCookies:
        self._require_enabled()
        self._check_member_authorization(request.grant_reference)
        with self.store.sessions.begin() as session:
            grant, row, _ = self._reservation(session, request.grant_reference)
            if grant.state not in {"ready", "handed_off"}:
                raise _conflict("COLLABORATION_GRANT_CONSUMED")
            raw_session = request.browser_session
            if raw_session and self._browser_conflicts(
                session, row, grant.actor, digest(raw_session)
            ):
                raise _conflict("COLLABORATION_BROWSER_CONFLICT")
            if not raw_session:
                raw_session = self._opaque(f"collaboration-session:{grant.id}")
            raw_ticket = self._opaque(f"collaboration-ticket:{grant.id}")
            if grant.state == "handed_off" and grant.browser_session_digest != digest(raw_session):
                raise _conflict("COLLABORATION_GRANT_CONSUMED")
            grant.browser_session_digest = digest(raw_session)
            grant.browser_ticket_digest = digest(raw_ticket)
            grant.state = "handed_off"
            return CollaborationCookies(
                browser_ticket=raw_ticket,
                browser_session=raw_session,
                max_age_seconds=86_400,
            )

    @staticmethod
    def _browser_conflicts(
        session: Session, row: CollaborationRow, actor: str, browser_digest: str
    ) -> bool:
        browser = session.scalar(
            select(BrowserSessionRow).where(
                BrowserSessionRow.session_digest == browser_digest,
                BrowserSessionRow.active == 1,
            )
        )
        if (
            browser is not None
            and browser.expires_at > _now()
            and (browser.launch_reference != row.launch_reference or actor != "owner")
        ):
            return True
        transports = session.scalars(
            select(CollaborationTransportRow).where(
                CollaborationTransportRow.browser_session_digest == browser_digest,
                CollaborationTransportRow.state.in_(tuple(_POSSIBLE | _PRE_SOCKET)),
            )
        )
        return any(
            (item.state in _POSSIBLE or (item.expires_at and item.expires_at > _now()))
            and (item.collaboration_id != row.id or item.actor != actor)
            for item in transports
        )

    def redeem(self, request: CollaborationRedeem) -> CollaborationAdmission:
        # This route only recognizes distinct collaboration tickets. Ordinary
        # tickets continue through the pre-existing contract.
        with self.store.sessions() as session:
            reservation_id = session.scalar(
                select(CollaborationTransportRow.id).where(
                    CollaborationTransportRow.browser_ticket_digest
                    == digest(request.browser_ticket),
                    CollaborationTransportRow.source == "member",
                )
            )
        if reservation_id is None:
            raise GatewayError("COLLABORATION_TICKET_NOT_FOUND", "Ticket is not collaborative", 404)
        self._require_enabled()
        self._check_member_authorization(reservation_id)
        with self.store.sessions.begin() as session:
            transport, row, launch = self._reservation(session, reservation_id)
            if (
                transport.browser_session_digest != digest(request.browser_session)
                or transport.state not in {"handed_off", "redeemed"}
                or (
                    launch.catalog_digest is not None
                    and launch.catalog_digest != request.catalog_digest
                )
                or row.runtime_id is None
                or transport.expires_at is None
            ):
                raise _conflict()
            transport.state = "redeemed"
            return CollaborationAdmission(
                collaboration_id=row.id,
                runtime_id=row.runtime_id,
                epoch=row.epoch,
                reservation_id=transport.id,
                actor=cast(Actor, transport.actor),
                writable=bool(transport.writable),
                input_allowed=True,
                original_tunnel_id=row.original_tunnel_id,
                expires_at=transport.expires_at.replace(tzinfo=timezone.utc),
                lease_id=row.lease_id,
            )

    def reserve(self, request: CollaborationReserve) -> CollaborationReserved:
        self._require_enabled()
        authorization = self._check_member_authorization(request.reservation_id)
        check_started_at = monotonic()
        with self.store.sessions.begin() as session:
            transport, row, _ = self._reservation(session, request.reservation_id)
            if (
                request.collaboration_id != row.id
                or request.runtime_id != row.runtime_id
                or request.epoch != row.epoch
                or transport.state != "redeemed"
                or transport.browser_session_digest != digest(request.browser_session)
                or transport.browser_ticket_digest != digest(request.browser_ticket)
                or self._browser_conflicts(
                    session, row, transport.actor, digest(request.browser_session)
                )
            ):
                raise _conflict("COLLABORATION_STALE_RESERVATION")
            authorization = _discount_authorization(authorization, check_started_at)
            if row.guest_departed:
                authorization = authorization.model_copy(
                    update={"guest_valid": False, "guest_max_age_ms": 0}
                )
            if not authorization.owner_valid or (
                transport.actor == "guest" and not authorization.guest_valid
            ):
                raise _conflict("COLLABORATION_AUTHORIZATION_EXPIRED")
            transport.state = "reserved"
        return CollaborationReserved(**authorization.model_dump())
