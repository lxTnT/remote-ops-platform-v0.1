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
    CollaborationOwnerTimeout,
    CollaborationPoll,
    CollaborationReceipt,
    CollaborationRedeem,
    CollaborationReserve,
    OperationKind,
    OrdinaryEnd,
    OrdinaryOpen,
    ReceiptKind,
)
from app.collaboration_transfer import START_PRESENT, append_transfer_event, transfer_body
from app.config import Settings
from app.errors import GatewayError
from app.models import (
    BrowserSessionRow,
    BrowserTicketRow,
    CollaborationRow,
    CollaborationTransportRow,
    EventRow,
    LaunchRow,
)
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
        self.timeouts: list[CollaborationOwnerTimeout] = []
        self.joins: list[dict[str, object]] = []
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

    def collaboration_guest_joined(self, **payload) -> None:
        if self.delivery_failed:
            raise GatewayError("CONTROL_UNREACHABLE", "Control API unavailable", 503)
        self.joins.append(payload)

    def collaboration_owner_timeout(self, payload: CollaborationOwnerTimeout) -> None:
        if self.delivery_failed:
            raise GatewayError("CONTROL_UNREACHABLE", "Control API unavailable", 503)
        self.timeouts.append(payload)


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


def test_shared_input_preserves_owner_file_role_and_positive_close(scope: Scope) -> None:
    anchor = scope.promote()
    guest, guest_cookies = scope.admit("guest", 1)
    assert not scope.control.joins
    assert guest.input_allowed and not guest.writable
    assert guest.original_tunnel_id == scope.original
    scope.receipt(guest.reservation_id, "opened")
    scope.receipt(guest.reservation_id, "opened")
    assert scope.control.joins == [{
        "collaboration_id": scope.id,
        "lease_id": scope.lease,
        "launch_reference": scope.launch,
        "original_tunnel_id": scope.original,
        "epoch": 1,
    }]
    assert scope.read().writer == "owner"
    with pytest.raises(GatewayError, match="context conflicts"):
        scope.coordinator.guard_legacy_browser(guest_cookies.browser_session)

    control = scope.command("control", target="guest", epoch=1)
    before = scope.read()
    with pytest.raises(GatewayError) as retired:
        scope.coordinator.operation(control)
    assert retired.value.code == "COLLABORATION_CONTROL_RETIRED"
    assert scope.read() == before
    assert not scope.coordinator.operation(
        control.model_copy(update={"kind": "inspect"})
    ).operation_observed

    scope.receipt(scope.original, "closed", epoch=0)
    owner, _ = scope.admit("owner", 1, scope.ordinary.browser_session)
    assert owner.input_allowed and owner.writable
    assert owner.original_tunnel_id == guest.original_tunnel_id
    scope.receipt(owner.reservation_id, "opened")
    assert len(scope.control.joins) == 1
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
    assert set(poll.close_transport_ids.split(",")) == {
        str(anchor), str(guest.reservation_id), str(owner.reservation_id)
    }
    receipt = {"command": stop.operation_id, "stop": stop.stop_generation}
    scope.receipt(owner.reservation_id, "closed", **receipt)
    with pytest.raises(GatewayError):
        scope.receipt(guest.reservation_id, "closed", command=uuid4(), stop=stop.stop_generation)
    scope.receipt(guest.reservation_id, "closed", **receipt)
    assert scope.read().state == "stopping" and not scope.control.deliveries
    scope.control.delivery_failed = True
    scope.receipt(anchor, "closed", **receipt)
    assert scope.read().state == "stopping"
    scope.receipt(scope.original, "desktop_retired", **receipt)
    closed = scope.read()
    assert (
        closed.state == "closed"
        and closed.witness_id
        and closed.runtime_generation == scope.runtime
    )
    assert not scope.control.deliveries

    scope.control.delivery_failed = False
    scope.receipt(anchor, "closed", **receipt)
    assert scope.read().witness_id == closed.witness_id
    assert scope.poll().kind == "finished"
    assert [item.witness_id for item in scope.control.deliveries] == [closed.witness_id]


def test_unconfirmed_join_audit_preserves_connection_and_logs_no_credentials(scope, caplog):
    scope.promote()
    guest, cookies = scope.admit("guest", 1)
    scope.control.delivery_failed = True
    scope.receipt(guest.reservation_id, "opened")
    assert not scope.control.joins
    assert scope.read().state == "active"
    assert "COLLABORATION_JOIN_AUDIT_UNCONFIRMED" in caplog.text
    assert cookies.browser_ticket not in caplog.text
    assert cookies.browser_session not in caplog.text


def test_presence_is_bound_to_desktop_and_recent_observation(scope: Scope, monkeypatch):
    scope.promote()
    guest, _ = scope.admit("guest", 1)
    scope.receipt(guest.reservation_id, "opened")
    assert scope.read().presence is None
    clock = [10.0]
    monkeypatch.setattr("app.collaboration.monotonic", lambda: clock[0])
    poll = CollaborationPoll.model_validate({
        "original_tunnel_id": str(scope.original), "runtime_id": str(scope.runtime),
        "presence_epoch": "1", "presence": "both", "owner_remaining_ms": "0",
    })
    scope.coordinator.poll(poll.model_copy(update={"runtime_id": uuid4()}))
    scope.coordinator.poll(poll.model_copy(update={"presence_epoch": 2}))
    assert scope.read().presence is None
    scope.coordinator.poll(poll)
    assert scope.read().presence == "both"
    clock[0] += 9
    assert scope.read().presence is None
    scope.receipt(scope.original, "closed", epoch=0)
    assert not scope.coordinator.poll(poll.model_copy(update={
        "presence": "away", "owner_remaining_ms": 96400
    })).guest_valid
    clock[0] += 2
    current = scope.read()
    assert current.presence == "away" and current.owner_remaining_ms == 94400


def test_guest_pauses_until_confirmed_owner_return(scope: Scope) -> None:
    scope.promote()
    guest, cookies = scope.admit("guest", 1)
    scope.receipt(guest.reservation_id, "opened")
    scope.receipt(scope.original, "closed", epoch=0)
    assert not scope.poll().guest_valid
    with pytest.raises(GatewayError):
        scope.coordinator.transfer_event(
            transfer_start(
                scope, guest.reservation_id, cookies.browser_ticket, cookies.browser_session
            )
        )
    scope.receipt(guest.reservation_id, "closed")
    with pytest.raises(GatewayError):
        scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))
    owner, _ = scope.admit("owner", 1, scope.ordinary.browser_session)
    with pytest.raises(GatewayError):
        scope.receipt(scope.original, "owner_timeout")
    assert not scope.poll().guest_valid
    scope.receipt(owner.reservation_id, "opened")
    assert scope.poll().guest_valid
    assert scope.admit("guest", 1)[0].input_allowed
    with pytest.raises(GatewayError):
        scope.receipt(scope.original, "owner_timeout")
    assert not scope.control.timeouts


def test_owner_timeout_retries_without_fabricating_close(scope: Scope) -> None:
    anchor = scope.promote()
    with pytest.raises(GatewayError):
        scope.receipt(scope.original, "owner_timeout")
    scope.receipt(scope.original, "closed", epoch=0)
    with pytest.raises(GatewayError):
        scope.receipt(scope.original, "owner_timeout", epoch=2)
    with pytest.raises(GatewayError):
        scope.receipt(anchor, "owner_timeout")
    scope.control.delivery_failed = True
    with pytest.raises(GatewayError):
        scope.receipt(scope.original, "owner_timeout")
    pending = scope.read()
    assert pending.state == "unknown" and not pending.witness_id
    assert pending.owner_timed_out and pending.runtime_generation == scope.runtime
    assert scope.poll().kind == "none"
    scope.control.delivery_failed = False
    restarted = CollaborationCoordinator(scope.coordinator.settings, scope.store, scope.control)
    restarted.replay_owner_timeout()
    assert scope.control.timeouts == [CollaborationOwnerTimeout(
        collaboration_id=scope.id, runtime_generation=scope.runtime, epoch=1,
        lease_id=scope.lease, launch_reference=scope.launch, original_tunnel_id=scope.original,
    )]
    assert not scope.poll().guest_valid
    stop, receipt = stop_window(scope)
    assert not scope.read().owner_timed_out
    scope.receipt(scope.original, "owner_timeout")
    restarted.replay_owner_timeout()
    restarted.replay_owner_timeout()
    assert len(scope.control.timeouts) == 1
    scope.receipt(anchor, "closed", **receipt)
    assert scope.read().state == "stopping"
    scope.receipt(scope.original, "desktop_retired", **receipt)
    assert scope.read().witness_id and scope.read().stop_operation_id == stop.operation_id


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


def test_departure_revokes_reserved_guest_input_and_preserves_owner(scope: Scope) -> None:
    scope.promote()
    guest, _ = scope.admit("guest", 1)
    assert guest.input_allowed and not guest.writable
    leave = scope.command("leave", actor="guest")
    assert scope.coordinator.operation(leave).state == "switching"
    poll = scope.poll()
    assert poll.command_id == leave.operation_id and poll.owner_valid and not poll.guest_valid
    assert poll.close_transport_ids == str(guest.reservation_id)
    with pytest.raises(GatewayError):
        scope.receipt(guest.reservation_id, "opened")
    scope.receipt(guest.reservation_id, "never_opened", command=leave.operation_id)
    assert scope.read().epoch == 1 and scope.read().writer == "owner"
    with pytest.raises(GatewayError):
        scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))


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
def test_guest_byte_evidence_survives_delivery_and_close(scope: Scope, direction: str) -> None:
    scope.promote()
    guest, cookies = scope.admit("guest", 1)
    scope.receipt(guest.reservation_id, "opened")
    payload = transfer_start(
        scope, guest.reservation_id, cookies.browser_ticket, cookies.browser_session
    ).model_copy(update={"direction": direction})
    worker = EventWorker(scope.coordinator.settings, scope.store, scope.control)
    started = scope.coordinator.transfer_event(payload)
    assert worker.run_once().event_id == started.event_id
    terminal = ExtensionTransferEventRequest.model_validate({
        **payload.model_dump(), "status": "COMPLETED", "byte_count": "16387",
        "reason_code": "TRANSFER_COMPLETED",
    })
    event = scope.coordinator.transfer_event(terminal)
    with pytest.raises(GatewayError) as pending:
        scope.receipt(guest.reservation_id, "closed")
    assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"
    assert worker.run_once().event_id == event.event_id
    scope.receipt(guest.reservation_id, "closed")
    delivered = scope.control.transfer_deliveries[-1]
    assert delivered["byte_count"] == 16387 and delivered["direction"] == direction
    assert delivered["collaboration"]["actor"] == "guest"
    assert delivered["lease_id"] == str(scope.lease)
    with pytest.raises(GatewayError, match="conflicts"):
        scope.coordinator.transfer_event(terminal.model_copy(update={"byte_count": 0}))
    with pytest.raises(ValueError):
        ExtensionTransferEventRequest.model_validate({
            **terminal.model_dump(exclude={"byte_count"}), "reason_code": "TRANSFER_ZERO_BYTES",
        })


@pytest.mark.parametrize("direction", ["UPLOAD", "DOWNLOAD"])
def test_stop_interrupts_owner_and_requires_audit_and_desktop_retirement(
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

    anchor = scope.promote()
    guest, cookies = scope.admit("guest", 1)
    assert guest.input_allowed and not guest.writable
    scope.receipt(guest.reservation_id, "opened")
    guest_transfer = transfer_start(
        scope, guest.reservation_id, cookies.browser_ticket, cookies.browser_session
    )
    scope.control.guest_valid = False
    with pytest.raises(GatewayError) as denied:
        scope.coordinator.transfer_event(guest_transfer)
    assert denied.value.code == "COLLABORATION_AUTHORIZATION_EXPIRED"
    scope.control.guest_valid = True

    stop, receipt = stop_window(scope)
    assert str(scope.original) in scope.poll().close_transport_ids.split(",")
    late_start = event.model_copy(update={"transfer_id": str(uuid4())})
    with pytest.raises(GatewayError) as frozen:
        scope.coordinator.transfer_event(late_start)
    assert frozen.value.code == "COLLABORATION_TRANSFER_NOT_WRITER"
    with pytest.raises(GatewayError) as stale_replay:
        scope.coordinator.transfer_event(event)
    assert stale_replay.value.code == "COLLABORATION_TRANSFER_NOT_WRITER"

    scope.receipt(guest.reservation_id, "closed", **receipt)
    scope.receipt(anchor, "closed", **receipt)
    with pytest.raises(GatewayError) as pending:
        scope.receipt(scope.original, "closed", **receipt)
    assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"
    scope.receipt(scope.original, "desktop_retired", **receipt)
    assert scope.read().state == "stopping" and not scope.control.deliveries
    with pytest.raises(GatewayError):
        scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))

    cancellation = worker.run_once()
    assert cancellation is not None
    assert cancellation.predecessor_key == original.event_key
    assert cancellation.body["status"] == "CANCELLED"
    assert cancellation.body["direction"] == direction
    assert cancellation.body["reason_code"] == "COLLABORATION_TRANSPORT_CLOSED"
    assert scope.read().state == "closed"
    scope.receipt(scope.original, "closed", **receipt)
    assert [payload["status"] for payload in scope.control.transfer_deliveries] == [
        "STARTED", "CANCELLED",
    ]
    assert [witness.operation_id for witness in scope.control.deliveries] == [stop.operation_id]


def stop_window(scope: Scope):
    stop = scope.command("stop", stop=uuid4())
    assert scope.coordinator.operation(stop).state == "stopping"
    return stop, {"command": stop.operation_id, "stop": stop.stop_generation}


@pytest.mark.parametrize("actor", ["owner", "guest"])
def test_member_file_events_use_exact_current_transport_and_settle_after_revocation(
    scope: Scope,
    actor: Actor,
) -> None:
    scope.promote()
    if actor == "owner":
        scope.receipt(scope.original, "closed", epoch=0)
    member, cookies = scope.admit(
        actor, 1, scope.ordinary.browser_session if actor == "owner" else None
    )
    scope.receipt(member.reservation_id, "opened")
    event = transfer_start(
        scope, member.reservation_id, cookies.browser_ticket, cookies.browser_session
    )
    with pytest.raises(GatewayError) as wrong_runtime:
        scope.coordinator.transfer_event(
            event.model_copy(update={"collaboration_runtime_id": uuid4()})
        )
    assert wrong_runtime.value.code == "COLLABORATION_TRANSFER_CONTEXT_INVALID"
    with pytest.raises(GatewayError) as wrong_ticket:
        scope.coordinator.transfer_event(
            event.model_copy(update={"browser_ticket": scope.ordinary.browser_ticket})
        )
    assert wrong_ticket.value.code == "COLLABORATION_TRANSFER_CONTEXT_INVALID"

    status = ExtensionTransferStatusRequest(
        browser_ticket=cookies.browser_ticket,
        browser_session=cookies.browser_session,
        collaboration_runtime_id=scope.runtime,
        guacamole_session_id=member.reservation_id,
    )
    assert scope.coordinator.transfer_status_scope(status) == (scope.lease, scope.launch)
    start = scope.coordinator.transfer_event(event)
    assert start.body["guacamole_session_id"] == str(scope.original)
    assert start.body["collaboration"] == {
        "id": str(scope.id),
        "actor": actor,
        "epoch": 1,
        "transport_id": str(member.reservation_id),
    }
    worker = EventWorker(scope.coordinator.settings, scope.store, scope.control)
    assert worker.run_once().event_id == start.event_id

    stop_window(scope)
    scope.store.revoke_launch(
        launch_reference=scope.launch, lease_id=scope.lease, expires_at=utcnow()
    )
    with pytest.raises(GatewayError):
        scope.coordinator.transfer_status_scope(status)
    finished = event.model_copy(update={"status": "CANCELLED", "reason_code": "TUNNEL_CLOSED"})
    terminal = scope.coordinator.transfer_event(finished)
    assert scope.coordinator.transfer_event(finished).event_id == terminal.event_id
    assert terminal.predecessor_key == start.event_key
    with pytest.raises(GatewayError) as conflict:
        scope.coordinator.transfer_event(finished.model_copy(update={"status": "COMPLETED"}))
    assert conflict.value.code == "EVENT_PAYLOAD_CONFLICT"
    assert worker.run_once().event_id == terminal.event_id


def test_closed_shared_guest_drains_own_transfer_without_revoking_owner(scope: Scope) -> None:
    scope.promote()
    guest, cookies = scope.admit("guest", 1)
    scope.receipt(guest.reservation_id, "opened")
    start = transfer_start(
        scope, guest.reservation_id, cookies.browser_ticket, cookies.browser_session
    )
    ready = scope.coordinator.transfer_event(start)
    worker = EventWorker(scope.coordinator.settings, scope.store, scope.control)
    assert worker.run_once().event_id == ready.event_id
    with pytest.raises(GatewayError) as pending:
        scope.receipt(guest.reservation_id, "closed")
    assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"
    terminal = worker.run_once()
    assert terminal.predecessor_key == ready.event_key
    assert terminal.body["status"] == "CANCELLED"
    assert terminal.body["collaboration"]["actor"] == "guest"
    assert scope.read().writer == "owner"
    with pytest.raises(GatewayError):
        scope.coordinator.transfer_event(start.model_copy(update={"transfer_id": "after-close"}))


def test_legacy_guest_writer_grant_cannot_open_or_start_but_settles_audit(scope: Scope) -> None:
    scope.promote()
    guest, cookies = scope.admit("guest", 1)
    assert guest.input_allowed and not guest.writable
    with scope.store.sessions.begin() as session:
        row = session.get(CollaborationRow, scope.id)
        transport = session.get(CollaborationTransportRow, guest.reservation_id)
        row.writer = row.selected_writer = "guest"
        transport.writable = 1
        transport.state = "handed_off"

    with pytest.raises(GatewayError) as redeem:
        scope.coordinator.redeem(CollaborationRedeem(
            browser_ticket=cookies.browser_ticket, browser_session=cookies.browser_session,
            catalog_digest=scope.catalog_digest,
        ))
    assert redeem.value.code == "COLLABORATION_STALE_RESERVATION"
    with scope.store.sessions.begin() as session:
        session.get(CollaborationTransportRow, guest.reservation_id).state = "redeemed"
    with pytest.raises(GatewayError) as reserve:
        scope.coordinator.reserve(CollaborationReserve(
            collaboration_id=scope.id, runtime_id=scope.runtime, epoch=1,
            reservation_id=guest.reservation_id,
            browser_ticket=cookies.browser_ticket, browser_session=cookies.browser_session,
        ))
    assert reserve.value.code == "COLLABORATION_STALE_RESERVATION"
    with scope.store.sessions.begin() as session:
        session.get(CollaborationTransportRow, guest.reservation_id).state = "reserved"
    with pytest.raises(GatewayError):
        scope.receipt(guest.reservation_id, "opened")
    with pytest.raises(GatewayError):
        scope.coordinator.operation(scope.command("grant", actor="guest", epoch=1))

    # Observe an already-open legacy guest and a positively delivered legacy
    # START as retained historical data, without creating new guest authority.
    event = transfer_start(
        scope, guest.reservation_id, cookies.browser_ticket, cookies.browser_session
    )
    with scope.store.sessions.begin() as session:
        row = session.get(CollaborationRow, scope.id)
        launch = session.get(LaunchRow, scope.launch)
        transport = session.get(CollaborationTransportRow, guest.reservation_id)
        transport.state = "open"
        start = append_transfer_event(
            session, launch, transport, event, transfer_body(launch, row, transport, event)
        )
        start.status = EventState.DELIVERED.value
        start_key = start.event_key

    with pytest.raises(GatewayError) as denied:
        scope.coordinator.transfer_event(event)
    assert denied.value.code == "COLLABORATION_TRANSFER_NOT_WRITER"
    with pytest.raises(GatewayError) as status:
        scope.coordinator.transfer_status_scope(ExtensionTransferStatusRequest(
            browser_ticket=cookies.browser_ticket, browser_session=cookies.browser_session,
            collaboration_runtime_id=scope.runtime, guacamole_session_id=guest.reservation_id,
        ))
    assert status.value.code == "COLLABORATION_TRANSFER_NOT_WRITER"

    stop_window(scope)
    legacy_terminal = scope.coordinator.transfer_event(event.model_copy(
        update={"status": "CANCELLED", "reason_code": "TUNNEL_CLOSED"}
    ))
    assert legacy_terminal.predecessor_key == start_key
    assert legacy_terminal.body["collaboration"]["actor"] == "guest"


@pytest.mark.parametrize("prior_unknown", [False, True])
def test_stop_distinguishes_rejected_and_uncertain_file_start(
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

    _, receipt = stop_window(scope)
    if prior_unknown:
        assert replay.status is EventState.MANUAL_HOLD
        with pytest.raises(GatewayError) as pending:
            scope.receipt(scope.original, "closed", **receipt)
        assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"
        assert scope.read().state == "stopping"
    else:
        assert replay.status is EventState.DEAD_LETTER
        scope.receipt(scope.original, "closed", **receipt)
        anchor = scope.poll().anchor_id
        assert anchor is not None
        scope.receipt(anchor, "closed", **receipt)
        scope.receipt(scope.original, "desktop_retired", **receipt)
        assert scope.read().state == "closed"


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

    _, receipt = stop_window(scope)
    with pytest.raises(GatewayError) as pending:
        scope.receipt(scope.original, "closed", **receipt)
    assert pending.value.code == "COLLABORATION_TRANSFER_DRAIN_PENDING"

    scope.control.transfer_error = None
    terminal = worker.run_once(now=now + timedelta(seconds=1))
    assert terminal.predecessor_key == ready.event_key
    assert terminal.body["status"] == "CANCELLED"
    anchor = scope.poll().anchor_id
    assert anchor is not None
    scope.receipt(anchor, "closed", **receipt)
    scope.receipt(scope.original, "desktop_retired", **receipt)
    assert scope.read().state == "closed"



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
        _, receipt = stop_window(scope)
        scope.receipt(scope.original, "closed", **receipt)
        anchor = scope.poll().anchor_id
        assert anchor is not None
        scope.receipt(anchor, "closed", **receipt)
        scope.receipt(scope.original, "desktop_retired", **receipt)
        assert scope.read().state == "closed"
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
