from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from app.client import EventSendResult
from app.collaboration import CollaborationCoordinator
from app.collaboration_schemas import (
    Actor,
    CollaborationAuthorization,
    CollaborationClosed,
    CollaborationHandoff,
    CollaborationOperation,
    CollaborationPoll,
    CollaborationReceipt,
    CollaborationRedeem,
    CollaborationReserve,
    OperationKind,
    OrdinaryEnd,
    OrdinaryOpen,
    ReceiptKind,
)
from app.collaboration_transfer import START_PRESENT
from app.config import Settings
from app.errors import GatewayError
from app.models import BrowserSessionRow, BrowserTicketRow, EventRow, LaunchRow
from app.schemas import ExtensionTransferEventRequest, ExtensionTransferStatusRequest
from app.security import digest
from app.service import EventWorker
from app.sql_store import SqlAlchemyStore
from app.store import EventState, utcnow


class Control:
    def __init__(self) -> None:
        self.guest_valid = True
        self.guest_max_age_ms = 10_000
        self.deliveries: list[CollaborationClosed] = []
        self.delivery_failed = False
        self.transfer_deliveries: list[dict[str, object]] = []
        self.transfer_error: GatewayError | None = None

    def collaboration_authorization(
        self, *, collaboration_id: UUID, lease_id: UUID, launch_reference: str
    ) -> CollaborationAuthorization:
        return CollaborationAuthorization(
            owner_valid=True,
            guest_valid=self.guest_valid,
            owner_max_age_ms=10_000,
            guest_max_age_ms=self.guest_max_age_ms,
        )

    def send_event(self, *, event_type: str, payload: dict[str, object]) -> EventSendResult:
        assert event_type == "transfer"
        if self.transfer_error is not None:
            raise self.transfer_error
        self.transfer_deliveries.append(payload)
        return EventSendResult(status_code=200)

    def collaboration_closed(self, payload: CollaborationClosed) -> None:
        if self.delivery_failed:
            raise GatewayError("CONTROL_UNREACHABLE", "Control API unavailable", 503)
        self.deliveries.append(payload)


class Scope:
    def __init__(self, store: SqlAlchemyStore, *, tracking: bool = True) -> None:
        self.control = Control()
        settings = Settings.model_validate(
            {
                "database_url": str(store.engine.url),
                "api_base_url": "https://api.invalid",
                "gateway_key": "synthetic-gateway-collaboration-key",
                "control_key": "synthetic-control-collaboration-key",
                "event_key": "synthetic-event-collaboration-key",
                "extension_key": "synthetic-extension-collaboration-key",
                "browser_cookie_secure": True,
                "browser_transport_mode": "https",
                "collaboration_enabled": True,
            }
        )
        self.store = store
        self.coordinator = CollaborationCoordinator(settings, store, self.control)
        self.id, self.original, self.lease, self.runtime = (uuid4() for _ in range(4))
        self.launch = "remote-launch:synthetic"
        self.catalog_digest = "a" * 64
        self.ordinary = OrdinaryOpen(
            browser_ticket="synthetic-ordinary-ticket",
            browser_session="synthetic-ordinary-session",
            runtime_id=self.runtime,
            transport_id=self.original,
        )
        now = utcnow().replace(tzinfo=None)
        expires = now + timedelta(minutes=5)
        session_id = uuid4()
        with self.store.sessions.begin() as session:
            session.add(
                LaunchRow(
                    launch_reference=self.launch,
                    lease_id=self.lease,
                    connection_id="synthetic-rdp",
                    fingerprint="a" * 64,
                    catalog_digest=self.catalog_digest,
                    collaboration_tracking=tracking,
                    state="ISSUED",
                    created_at=now,
                    expires_at=expires,
                )
            )
            session.add(
                BrowserSessionRow(
                    id=session_id,
                    lease_id=self.lease,
                    launch_reference=self.launch,
                    session_digest=digest(self.ordinary.browser_session),
                    created_at=now,
                    expires_at=expires,
                )
            )
            session.add(
                BrowserTicketRow(
                    id=uuid4(),
                    ticket_digest=digest(self.ordinary.browser_ticket),
                    session_id=session_id,
                    launch_reference=self.launch,
                    attempt_id=uuid4(),
                    expires_at=expires,
                    operation="INITIAL_REDEEM",
                    state="CONSUMED",
                )
            )
        if tracking:
            self.coordinator.ordinary_open(self.ordinary)
        with self.store.sessions.begin() as session:
            session.add(
                EventRow(
                    event_id=uuid4(),
                    event_key=f"connect|{self.lease}|{self.launch}|{self.original}",
                    event_type="connect",
                    lease_id=self.lease,
                    launch_reference=self.launch,
                    guacamole_session_id=str(self.original),
                    body="{}",
                    body_sha256="b" * 64,
                    status="DELIVERED",
                    next_attempt_at=now,
                    created_at=now,
                    delivered_at=now,
                    ticket_digest=digest(self.ordinary.browser_ticket),
                    browser_session_digest=digest(self.ordinary.browser_session),
                )
            )

    def command(
        self,
        kind: OperationKind,
        *,
        actor: Actor = "owner",
        epoch: int | None = None,
        target: Actor | None = None,
        stop: UUID | None = None,
    ) -> CollaborationOperation:
        return CollaborationOperation(
            kind=kind,
            collaboration_id=self.id,
            operation_id=uuid4(),
            lease_id=self.lease,
            launch_reference=self.launch,
            original_tunnel_id=self.original,
            actor=actor,
            expected_epoch=epoch,
            target=target,
            stop_generation=stop,
        )

    def poll(self):
        return self.coordinator.poll(
            CollaborationPoll(
                original_tunnel_id=self.original,
                runtime_id=self.runtime,
            )
        )

    def receipt(
        self,
        transport: UUID,
        kind: ReceiptKind,
        *,
        epoch: int = 1,
        command: UUID | None = None,
        stop: UUID | None = None,
    ) -> None:
        self.coordinator.receipt(
            CollaborationReceipt(
                collaboration_id=self.id,
                runtime_id=self.runtime,
                command_id=command,
                epoch=epoch,
                kind=kind,
                transport_id=transport,
                stop_generation=stop,
            )
        )

    def read(self):
        return self.coordinator.operation(self.command("inspect"))

    def promote(self) -> UUID:
        operation = self.command("prepare")
        start = self.coordinator.operation(operation)
        assert self.coordinator.operation(operation) == start
        assert start.state == "preparing" and start.writer is None
        command = self.poll()
        assert command.kind == "prepare" and command.owner_valid
        assert command.anchor_id is not None
        self.receipt(command.anchor_id, "promoted", command=operation.operation_id)
        active = self.read()
        assert active.state == "active" and active.writer == "owner"
        assert active.revision > start.revision
        with pytest.raises(GatewayError, match="context conflicts"):
            self.coordinator.guard_legacy_launch(self.launch)
        return command.anchor_id

    def admit(self, actor: Actor, epoch: int, browser_session: str | None = None):
        operation = self.command("grant", actor=actor, epoch=epoch)
        snapshot = self.coordinator.operation(operation)
        assert snapshot.grant_reference is not None
        inspection = self.coordinator.operation(operation.model_copy(update={"kind": "inspect"}))
        assert (
            inspection.operation_observed and inspection.grant_reference == snapshot.grant_reference
        )
        cookies = self.coordinator.browser_handoff(
            CollaborationHandoff(
                grant_reference=snapshot.grant_reference,
                browser_session=browser_session,
            )
        )
        redeem = CollaborationRedeem(
            browser_ticket=cookies.browser_ticket,
            browser_session=cookies.browser_session,
            catalog_digest=self.catalog_digest,
        )
        with pytest.raises(GatewayError, match="context conflicts"):
            self.coordinator.redeem(redeem.model_copy(update={"browser_session": "different"}))
        grant = self.coordinator.redeem(redeem)
        reserve = CollaborationReserve(
            collaboration_id=self.id,
            runtime_id=self.runtime,
            epoch=epoch,
            reservation_id=grant.reservation_id,
            browser_session=cookies.browser_session,
            browser_ticket=cookies.browser_ticket,
        )
        assert self.coordinator.reserve(reserve).reserved
        with pytest.raises(GatewayError, match="context conflicts"):
            self.coordinator.reserve(reserve)
        return grant, cookies


@pytest.fixture
def scope(tmp_path) -> Scope:
    store = SqlAlchemyStore(f"sqlite:///{(tmp_path / 'gateway.db').as_posix()}")
    store.initialize_schema()
    return Scope(store)


def test_original_observer_writer_reclaim_and_stop_use_positive_exact_evidence(
    scope: Scope,
) -> None:
    anchor = scope.promote()
    guest, guest_cookies = scope.admit("guest", 1)
    assert not guest.writable
    scope.receipt(guest.reservation_id, "opened")
    assert scope.read().writer == "owner"
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.coordinator.guard_legacy_browser(guest_cookies.browser_session)

    transfer = scope.command("control", target="guest", epoch=1)
    switching = scope.coordinator.operation(transfer)
    assert switching.epoch == 1 and switching.state == "switching" and switching.writer is None
    poll = scope.poll()
    assert poll.kind == "control"
    assert set(poll.close_transport_ids.split(",")) == {
        str(scope.original),
        str(guest.reservation_id),
    }
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))
    scope.receipt(guest.reservation_id, "closed", command=transfer.operation_id)
    assert scope.read().state == "switching"
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.receipt(scope.original, "closed", command=uuid4())
    scope.receipt(scope.original, "closed", command=transfer.operation_id)
    assert scope.read().epoch == 2 and scope.read().writer is None
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.coordinator.operation(transfer.model_copy(update={"target": "owner"}))

    writer, _ = scope.admit("guest", 2, guest_cookies.browser_session)
    owner, owner_cookies = scope.admit("owner", 2, scope.ordinary.browser_session)
    assert writer.writable and not owner.writable
    assert scope.read().writer is None
    scope.receipt(writer.reservation_id, "opened", epoch=2)
    scope.receipt(owner.reservation_id, "opened", epoch=2)
    assert scope.read().writer == "guest"

    reclaim = scope.command("control", target="owner", epoch=2)
    scope.coordinator.operation(reclaim)
    scope.receipt(owner.reservation_id, "closed", epoch=2, command=reclaim.operation_id)
    scope.receipt(writer.reservation_id, "closed", epoch=2, command=reclaim.operation_id)
    owner, _ = scope.admit("owner", 3, owner_cookies.browser_session)
    assert owner.writable
    scope.receipt(owner.reservation_id, "opened", epoch=3)
    assert scope.read().writer == "owner"

    with pytest.raises(GatewayError) as revoke:
        scope.store.revoke_launch(
            launch_reference=scope.launch,
            lease_id=scope.lease,
            expires_at=utcnow(),
        )
    assert revoke.value.code == "COLLABORATION_STOP_REQUIRED"
    stop = scope.command("stop", stop=uuid4())
    assert scope.coordinator.operation(stop).state == "stopping"
    scope.store.revoke_launch(
        launch_reference=scope.launch,
        lease_id=scope.lease,
        expires_at=utcnow(),
    )
    poll = scope.poll()
    assert poll.kind == "stop"
    assert set(poll.close_transport_ids.split(",")) == {str(anchor), str(owner.reservation_id)}
    scope.receipt(
        owner.reservation_id,
        "closed",
        command=stop.operation_id,
        epoch=3,
        stop=stop.stop_generation,
    )
    assert scope.read().state == "stopping" and not scope.control.deliveries
    scope.control.delivery_failed = True
    scope.receipt(anchor, "closed", command=stop.operation_id, epoch=3, stop=stop.stop_generation)
    assert scope.read().state == "stopping"
    scope.receipt(
        scope.original,
        "desktop_retired",
        command=stop.operation_id,
        epoch=3,
        stop=stop.stop_generation,
    )
    closed = scope.read()
    assert (
        closed.state == "closed"
        and closed.witness_id
        and closed.runtime_generation == scope.runtime
    )
    assert not scope.control.deliveries

    scope.control.delivery_failed = False
    scope.receipt(anchor, "closed", command=stop.operation_id, epoch=3, stop=stop.stop_generation)
    assert scope.read().witness_id == closed.witness_id
    assert scope.poll().kind == "finished"
    assert [item.witness_id for item in scope.control.deliveries] == [closed.witness_id]


def test_delayed_prepare_cannot_cross_earlier_stop(scope: Scope) -> None:
    stop = scope.command("stop", stop=uuid4())
    assert scope.coordinator.operation(stop).state == "stopping"
    assert scope.poll().close_transport_ids == str(scope.original)
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.coordinator.operation(scope.command("prepare"))
    scope.receipt(scope.original, "closed", command=stop.operation_id, stop=stop.stop_generation)
    scope.receipt(
        scope.original, "desktop_retired", command=stop.operation_id, stop=stop.stop_generation
    )
    assert scope.read().state == "closed"


def test_prior_ordinary_close_wins_over_late_promotion(scope: Scope) -> None:
    prepare = scope.command("prepare")
    scope.coordinator.operation(prepare)
    anchor = scope.poll().anchor_id
    assert anchor is not None
    scope.coordinator.ordinary_end(OrdinaryEnd(**scope.ordinary.model_dump(), kind="closed"))
    assert scope.read().state == "unknown"
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.receipt(anchor, "promoted", command=prepare.operation_id)
    stop = scope.command("stop", stop=uuid4())
    assert scope.coordinator.operation(stop).state == "stopping"
    assert scope.poll().close_transport_ids == str(anchor)
    scope.receipt(anchor, "never_opened", command=stop.operation_id, stop=stop.stop_generation)
    scope.receipt(
        scope.original, "desktop_retired", command=stop.operation_id, stop=stop.stop_generation
    )
    assert scope.read().state == "closed"


def test_guest_connection_cannot_replace_owner_browser_scope(scope: Scope) -> None:
    scope.promote()
    guest = scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))
    assert guest.grant_reference is not None
    with pytest.raises(GatewayError) as conflict:
        scope.coordinator.browser_handoff(
            CollaborationHandoff(
                grant_reference=guest.grant_reference,
                browser_session=scope.ordinary.browser_session,
            )
        )
    assert conflict.value.code == "COLLABORATION_BROWSER_CONFLICT"
    scope.control.guest_valid = False
    with pytest.raises(GatewayError) as revoked:
        scope.coordinator.browser_handoff(
            CollaborationHandoff(grant_reference=guest.grant_reference)
        )
    assert revoked.value.code == "COLLABORATION_AUTHORIZATION_EXPIRED"


def test_departure_revokes_guest_during_a_pending_transfer(scope: Scope) -> None:
    scope.promote()
    guest, _ = scope.admit("guest", 1)
    scope.receipt(guest.reservation_id, "opened")
    transfer = scope.command("control", target="guest", epoch=1)
    scope.coordinator.operation(transfer)
    scope.coordinator.operation(scope.command("leave", actor="guest"))
    poll = scope.poll()
    assert poll.command_id == transfer.operation_id and not poll.guest_valid
    scope.receipt(guest.reservation_id, "closed", command=transfer.operation_id)
    scope.receipt(scope.original, "closed", command=transfer.operation_id)
    assert scope.read().epoch == 2 and scope.read().writer is None
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.coordinator.operation(scope.command("grant", actor="guest", epoch=2))
    scope.coordinator.operation(scope.command("control", target="owner", epoch=2))
    owner, _ = scope.admit("owner", 3, scope.ordinary.browser_session)
    assert owner.writable


def test_reserved_unknown_connection_stays_in_stop_fence_when_disabled(scope: Scope) -> None:
    anchor = scope.promote()
    guest, _ = scope.admit("guest", 1)
    scope.coordinator.settings.collaboration_enabled = False
    assert not scope.poll().owner_valid
    with pytest.raises(GatewayError) as disabled:
        scope.coordinator.operation(scope.command("grant", actor="owner", epoch=1))
    assert disabled.value.code == "COLLABORATION_DISABLED"

    stop = scope.command("stop", stop=uuid4())
    scope.coordinator.operation(stop)
    assert str(guest.reservation_id) in scope.poll().close_transport_ids.split(",")
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.receipt(guest.reservation_id, "opened")
    scope.receipt(anchor, "closed", command=stop.operation_id, stop=stop.stop_generation)
    scope.receipt(scope.original, "closed", command=stop.operation_id, stop=stop.stop_generation)
    assert scope.read().state == "stopping"
    scope.receipt(
        guest.reservation_id, "never_opened", command=stop.operation_id, stop=stop.stop_generation
    )
    scope.receipt(
        scope.original, "desktop_retired", command=stop.operation_id, stop=stop.stop_generation
    )
    assert scope.read().state == "closed"


def test_expired_guest_authorization_does_not_shorten_owner_window(scope: Scope) -> None:
    scope.promote()
    scope.control.guest_max_age_ms = 1
    command = scope.poll()
    assert command.owner_valid and command.owner_max_age_ms > 9_000
    assert not command.guest_valid and command.guest_max_age_ms == 0
    guest = scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))
    assert guest.grant_reference is not None
    with pytest.raises(GatewayError) as denied:
        scope.coordinator.browser_handoff(
            CollaborationHandoff(grant_reference=guest.grant_reference)
        )
    assert denied.value.code == "COLLABORATION_AUTHORIZATION_EXPIRED"
    scope.coordinator.operation(scope.command("leave", actor="guest"))
    scope.control.guest_max_age_ms = 9_000
    command = scope.poll()
    assert command.owner_valid and not command.guest_valid and command.guest_max_age_ms == 0


def test_non_opted_launch_creates_no_ordinary_reservation_or_collaboration(tmp_path) -> None:
    store = SqlAlchemyStore(f"sqlite:///{(tmp_path / 'ordinary.db').as_posix()}")
    store.initialize_schema()
    scope = Scope(store, tracking=False)
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.coordinator.ordinary_open(scope.ordinary)
    with pytest.raises(GatewayError) as denied:
        scope.coordinator.operation(scope.command("prepare"))
    assert denied.value.code == "COLLABORATION_LAUNCH_NOT_ELIGIBLE"
    scope.coordinator.guard_legacy_launch(scope.launch)
    scope.coordinator.guard_legacy_browser(scope.ordinary.browser_session, reconnect=True)


def transfer_start(
    scope: Scope, transport: UUID, ticket: str, browser_session: str
) -> ExtensionTransferEventRequest:
    return ExtensionTransferEventRequest(
        guacamole_session_id=str(transport),
        collaboration_runtime_id=scope.runtime,
        browser_ticket=ticket,
        browser_session=browser_session,
        transfer_id=str(uuid4()),
        status="STARTED",
        direction="UPLOAD",
        extension="txt",
        reason_code="TRANSFER_STARTED",
        file_name_digest="a" * 64,
    )


@pytest.mark.parametrize("direction", ["UPLOAD", "DOWNLOAD"])
def test_control_interrupts_old_writer_and_waits_for_audit_before_grant(
    scope: Scope, direction: str
) -> None:
    event = transfer_start(
        scope, scope.original, scope.ordinary.browser_ticket, scope.ordinary.browser_session
    ).model_copy(update={"direction": direction})
    original = scope.coordinator.transfer_event(event)
    worker = EventWorker(scope.coordinator.settings, scope.store, scope.control)
    assert worker.run_once().event_id == original.event_id
    delivered = scope.coordinator.transfer_event(event)
    assert delivered.event_id == original.event_id and delivered.status is EventState.DELIVERED
    assert "collaboration" not in delivered.body

    scope.promote()
    observer, observer_cookies = scope.admit("guest", 1)
    scope.receipt(observer.reservation_id, "opened")
    observer_transfer = transfer_start(
        scope,
        observer.reservation_id,
        observer_cookies.browser_ticket,
        observer_cookies.browser_session,
    )
    with pytest.raises(GatewayError) as denied:
        scope.coordinator.transfer_event(observer_transfer)
    assert denied.value.code == "COLLABORATION_TRANSFER_NOT_WRITER"

    switch = scope.command("control", target="guest", epoch=1)
    assert scope.coordinator.operation(switch).state == "switching"
    assert str(scope.original) in scope.poll().close_transport_ids.split(",")
    late_start = event.model_copy(update={"transfer_id": str(uuid4())})
    with pytest.raises(GatewayError) as frozen:
        scope.coordinator.transfer_event(late_start)
    assert frozen.value.code == "COLLABORATION_TRANSFER_NOT_WRITER"
    with pytest.raises(GatewayError) as stale_replay:
        scope.coordinator.transfer_event(event)
    assert stale_replay.value.code == "COLLABORATION_TRANSFER_NOT_WRITER"

    scope.receipt(observer.reservation_id, "closed", command=switch.operation_id)
    with pytest.raises(GatewayError) as pending:
        scope.receipt(scope.original, "closed", command=switch.operation_id)
    assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"
    assert scope.read().epoch == 1
    with pytest.raises(GatewayError):
        scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))

    cancellation = worker.run_once()
    assert cancellation is not None
    assert cancellation.predecessor_key == original.event_key
    assert cancellation.body["status"] == "CANCELLED"
    assert cancellation.body["direction"] == direction
    assert cancellation.body["reason_code"] == "COLLABORATION_TRANSPORT_CLOSED"
    assert scope.read().epoch == 2
    scope.receipt(scope.original, "closed", command=switch.operation_id)

    writer, cookies = scope.admit("guest", 2, observer_cookies.browser_session)
    scope.receipt(writer.reservation_id, "opened", epoch=2)
    member_event = transfer_start(
        scope, writer.reservation_id, cookies.browser_ticket, cookies.browser_session
    ).model_copy(update={"direction": direction})
    with pytest.raises(GatewayError) as wrong_runtime:
        scope.coordinator.transfer_event(
            member_event.model_copy(update={"collaboration_runtime_id": uuid4()})
        )
    assert wrong_runtime.value.code == "COLLABORATION_TRANSFER_CONTEXT_INVALID"
    with pytest.raises(GatewayError) as wrong_ticket:
        scope.coordinator.transfer_event(
            member_event.model_copy(update={"browser_ticket": scope.ordinary.browser_ticket})
        )
    assert wrong_ticket.value.code == "COLLABORATION_TRANSFER_CONTEXT_INVALID"

    status = ExtensionTransferStatusRequest(
        browser_ticket=cookies.browser_ticket,
        browser_session=cookies.browser_session,
        collaboration_runtime_id=scope.runtime,
        guacamole_session_id=writer.reservation_id,
    )
    assert scope.coordinator.transfer_status_scope(status) == (scope.lease, scope.launch)
    guest_start = scope.coordinator.transfer_event(member_event)
    assert guest_start.body["guacamole_session_id"] == str(scope.original)
    assert guest_start.body["collaboration"] == {
        "id": str(scope.id),
        "actor": "guest",
        "epoch": 2,
        "transport_id": str(writer.reservation_id),
    }
    assert worker.run_once().event_id == guest_start.event_id

    stop = scope.command("stop", stop=uuid4())
    scope.coordinator.operation(stop)
    scope.store.revoke_launch(
        launch_reference=scope.launch, lease_id=scope.lease, expires_at=utcnow()
    )
    with pytest.raises(GatewayError):
        scope.coordinator.transfer_status_scope(status)
    finished = member_event.model_copy(
        update={"status": "CANCELLED", "reason_code": "TUNNEL_CLOSED"}
    )
    terminal = scope.coordinator.transfer_event(finished)
    assert scope.coordinator.transfer_event(finished).event_id == terminal.event_id
    assert terminal.predecessor_key == guest_start.event_key
    with pytest.raises(GatewayError) as conflict:
        scope.coordinator.transfer_event(finished.model_copy(update={"status": "COMPLETED"}))
    assert conflict.value.code == "EVENT_PAYLOAD_CONFLICT"
    assert worker.run_once().event_id == terminal.event_id
    assert [payload["status"] for payload in scope.control.transfer_deliveries] == [
        "STARTED",
        "CANCELLED",
        "STARTED",
        "CANCELLED",
    ]


@pytest.mark.parametrize("prior_unknown", [False, True])
def test_control_distinguishes_rejected_and_uncertain_file_start(
    scope: Scope, prior_unknown: bool
) -> None:
    scope.promote()
    start = transfer_start(
        scope, scope.original, scope.ordinary.browser_ticket, scope.ordinary.browser_session
    )
    ready = scope.coordinator.transfer_event(start)
    worker = EventWorker(scope.coordinator.settings, scope.store, scope.control)
    now = utcnow()
    if prior_unknown:
        scope.control.transfer_error = GatewayError("COMMIT_RESULT_UNKNOWN", "Unknown", 503)
        assert worker.run_once(now=now).event_id == ready.event_id
        now += timedelta(seconds=scope.coordinator.settings.backoff_seconds[0] + 1)
    scope.control.transfer_error = GatewayError("REMOTE_EVENT_UNAUTHORIZED", "Rejected", 401)
    assert worker.run_once(now=now).event_id == ready.event_id
    replay = scope.coordinator.transfer_event(start)

    switch = scope.command("control", target="guest", epoch=1)
    assert scope.coordinator.operation(switch).state == "switching"
    if prior_unknown:
        assert replay.status is EventState.MANUAL_HOLD
        with pytest.raises(GatewayError) as pending:
            scope.receipt(scope.original, "closed", command=switch.operation_id)
        assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"
        assert scope.read().state == "switching"
    else:
        assert replay.status is EventState.DEAD_LETTER
        scope.receipt(scope.original, "closed", command=switch.operation_id)
        assert scope.read().epoch == 2


def test_recovered_start_audit_settles_close_without_readmission(scope: Scope) -> None:
    scope.promote()
    start = transfer_start(
        scope, scope.original, scope.ordinary.browser_ticket, scope.ordinary.browser_session
    )
    ready = scope.coordinator.transfer_event(start)
    worker = EventWorker(scope.coordinator.settings, scope.store, scope.control)

    now = utcnow()
    scope.control.transfer_error = GatewayError("COMMIT_RESULT_UNKNOWN", "Unknown", 503)
    assert worker.run_once(now=now).event_id == ready.event_id
    assert scope.store.find_event(ready.event_key).status is EventState.RETRYABLE

    now += timedelta(seconds=scope.coordinator.settings.backoff_seconds[0] + 1)
    scope.control.transfer_error = GatewayError(START_PRESENT, "Audit start exists", 409)
    assert worker.run_once(now=now).event_id == ready.event_id
    audit = scope.store.find_event(ready.event_key)
    assert audit.status is EventState.DELIVERED
    assert audit.last_error_code == START_PRESENT
    with pytest.raises(GatewayError) as denied:
        scope.coordinator.transfer_event(start)
    assert denied.value.code == START_PRESENT

    switch = scope.command("control", target="guest", epoch=1)
    assert scope.coordinator.operation(switch).state == "switching"
    with pytest.raises(GatewayError) as pending:
        scope.receipt(scope.original, "closed", command=switch.operation_id)
    assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"

    scope.control.transfer_error = None
    terminal = worker.run_once(now=now + timedelta(seconds=1))
    assert terminal.predecessor_key == ready.event_key
    assert terminal.body["status"] == "CANCELLED"
    assert scope.read().epoch == 2



@pytest.mark.parametrize("close_first", [False, True])
def test_definitely_unadmitted_start_leaves_no_ready_terminal(
    scope: Scope, close_first: bool
) -> None:
    scope.promote()
    start = transfer_start(
        scope, scope.original, scope.ordinary.browser_ticket, scope.ordinary.browser_session
    )
    original = scope.coordinator.transfer_event(start)
    failed = start.model_copy(
        update={"status": "FAILED", "reason_code": "TRANSFER_START_AUDIT_FAILED"}
    )
    worker = EventWorker(scope.coordinator.settings, scope.store, scope.control)

    if close_first:
        switch = scope.command("control", target="guest", epoch=1)
        assert scope.coordinator.operation(switch).state == "switching"
        scope.receipt(scope.original, "closed", command=switch.operation_id)
        assert scope.read().epoch == 2
        assert scope.store.find_event(original.event_key).status is EventState.CANCELLED
        with pytest.raises(GatewayError) as denied:
            scope.coordinator.transfer_event(failed)
        assert denied.value.code == "TRANSFER_START_NOT_ADMITTED"
        assert worker.run_once() is None
    else:
        terminal = scope.coordinator.transfer_event(failed)
        scope.control.transfer_error = GatewayError("REMOTE_EVENT_UNAUTHORIZED", "Rejected", 401)
        assert worker.run_once().event_id == original.event_id
        assert scope.store.find_event(original.event_key).status is EventState.DEAD_LETTER
        assert worker.run_once() is None
        assert scope.store.find_event(terminal.event_key).status is EventState.CANCELLED
        assert scope.coordinator.transfer_event(failed).event_id == terminal.event_id
