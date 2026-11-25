from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from email.message import Message
from http.client import HTTPResponse
from pathlib import Path
from typing import NoReturn, cast
from urllib.error import HTTPError
from urllib.request import Request
from uuid import UUID, uuid4

import pytest
from pydantic import AnyHttpUrl, SecretStr

from app.adapters import FakeGuacamoleAdapter, GuacamoleAdapter, HandoffRequest, HandoffResult
from app.canonical import canonical_json_bytes
from app.client import ControlClient, EventSendResult
from app.collaboration_transfer import START_PRESENT
from app.config import Settings
from app.errors import GatewayError
from app.models import LaunchRow
from app.schemas import (
    AuthorizeResponse,
    CommitResponse,
    ConnectEvent,
    DisconnectEvent,
    Operation,
    RevokeReason,
    RevokeRequest,
)
from app.security import digest
from app.service import EventWorker, GatewayService
from app.sql_store import SqlAlchemyStore
from app.store import (
    EventState,
    LaunchState,
    MemoryStore,
    parse_pending_connect_key,
    pending_connect_key,
)


class FakeControl:
    def __init__(self) -> None:
        self.authorizations: list[dict[str, object]] = []
        self.commits: list[dict[str, object]] = []
        self.events: list[dict[str, object]] = []
        self.fail_events = 0
        self.fail_event_status = 503

    def authorize(
        self,
        *,
        lease_id: UUID,
        launch_reference: str,
        redeem_attempt_id: UUID,
        operation: Operation,
    ) -> AuthorizeResponse:
        self.authorizations.append(
            {
                "lease_id": lease_id,
                "launch_reference": launch_reference,
                "redeem_attempt_id": redeem_attempt_id,
                "operation": operation,
            }
        )
        return AuthorizeResponse(
            authorization_id=uuid4(),
            lease_id=lease_id,
            launch_reference=launch_reference,
            operation=operation,
            lease_status="LEASED" if operation == Operation.INITIAL_REDEEM else "DISCONNECTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            connected_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            claim_expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )

    def commit(
        self,
        *,
        authorization_id: UUID,
        lease_id: UUID,
        launch_reference: str,
        browser_session_digest: str,
    ) -> CommitResponse:
        self.commits.append(
            {
                "authorization_id": authorization_id,
                "lease_id": lease_id,
                "launch_reference": launch_reference,
                "browser_session_digest": browser_session_digest,
            }
        )
        return CommitResponse(
            authorization_id=authorization_id,
            lease_id=lease_id,
            launch_reference=launch_reference,
            status="COMMITTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    def send_event(self, *, event_type: str, payload: dict[str, object]) -> EventSendResult:
        if self.fail_events:
            self.fail_events -= 1
            raise GatewayError(
                "CONTROL_API_UNAVAILABLE", "Control API request failed", self.fail_event_status
            )
        self.events.append({"event_type": event_type, "payload": payload})
        return EventSendResult(status_code=200)


class CollisionStore(MemoryStore):
    """Insert the winner and make the current request observe a uniqueness race."""

    def __init__(self) -> None:
        super().__init__()
        self.raced = False

    def create_session_and_ticket(self, session, ticket) -> None:  # type: ignore[no-untyped-def]
        if not self.raced:
            self.raced = True
            super().create_session_and_ticket(session, ticket)
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "session conflict", 409)
        super().create_session_and_ticket(session, ticket)


class FlakyCommitStore(MemoryStore):
    def __init__(self) -> None:
        super().__init__()
        self.fail_next_commit = True

    def commit_claim(self, claim_id: UUID, session_digest: str) -> None:
        if self.fail_next_commit:
            self.fail_next_commit = False
            raise RuntimeError("synthetic local persistence failure")
        super().commit_claim(claim_id, session_digest)


class InvalidHandoffAdapter:
    def handoff(self, request: HandoffRequest) -> HandoffResult:
        del request
        return HandoffResult(location="/guacamole/#/evil")


class MismatchedCommitControl(FakeControl):
    def commit(
        self,
        *,
        authorization_id: UUID,
        lease_id: UUID,
        launch_reference: str,
        browser_session_digest: str,
    ) -> CommitResponse:
        response = super().commit(
            authorization_id=authorization_id,
            lease_id=lease_id,
            launch_reference=launch_reference,
            browser_session_digest=browser_session_digest,
        )
        return response.model_copy(update={"launch_reference": "remote-launch:other"})


class InvalidAuthorizeControl(FakeControl):
    def __init__(self, *, lease_status: str | None = None, expired: bool = False) -> None:
        super().__init__()
        self.lease_status = lease_status
        self.expired = expired

    def authorize(
        self,
        *,
        lease_id: UUID,
        launch_reference: str,
        redeem_attempt_id: UUID,
        operation: Operation,
    ) -> AuthorizeResponse:
        response = super().authorize(
            lease_id=lease_id,
            launch_reference=launch_reference,
            redeem_attempt_id=redeem_attempt_id,
            operation=operation,
        )
        updates: dict[str, object] = {}
        if self.lease_status is not None:
            updates["lease_status"] = self.lease_status
        if self.expired:
            updates["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        return response.model_copy(update=updates)


def make_service(
    *, adapter: FakeGuacamoleAdapter | None = None
) -> tuple[GatewayService, MemoryStore, FakeControl]:
    settings = Settings(
        database_url=SecretStr("mysql+pymysql://gateway:secret@mysql:3306/gateway?charset=utf8mb4"),
        api_base_url=AnyHttpUrl("https://api.test"),
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
        browser_transport_mode="https",
        browser_allowed_origins=[AnyHttpUrl("https://ops.test")],
        handoff_allowed_paths=["/guacamole/"],
    )
    store = MemoryStore()
    control = FakeControl()
    return GatewayService(settings, store=store, control=control, adapter=adapter), store, control


def make_custom_service(
    store: MemoryStore,
    *,
    adapter: GuacamoleAdapter | None = None,
    control: FakeControl | None = None,
) -> tuple[GatewayService, MemoryStore, FakeControl]:
    settings = Settings(
        database_url=SecretStr("mysql+pymysql://gateway:secret@mysql:3306/gateway?charset=utf8mb4"),
        api_base_url=AnyHttpUrl("https://api.test"),
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
        browser_transport_mode="https",
        browser_allowed_origins=[AnyHttpUrl("https://ops.test")],
        handoff_allowed_paths=["/guacamole/"],
    )
    configured_control = control or FakeControl()
    return (
        GatewayService(settings, store=store, control=configured_control, adapter=adapter),
        store,
        configured_control,
    )


def issue(service: GatewayService) -> tuple[UUID, str]:
    lease_id = uuid4()
    reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="conn-1",
        lease_id=lease_id,
        launch_reference=reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    return lease_id, reference


def test_launch_is_idempotent_and_conflicts_on_fingerprint() -> None:
    service, store, _ = make_service()
    lease_id, reference = issue(service)
    launch = store.get_launch(reference)
    assert launch is not None
    first = service.issue_launch(
        connection_id="conn-1",
        lease_id=lease_id,
        launch_reference=reference,
        expires_at=launch.expires_at,
    )
    assert first.launch_reference == reference
    with pytest.raises(GatewayError, match="conflicts"):
        service.issue_launch(
            connection_id="different",
            lease_id=lease_id,
            launch_reference=reference,
            expires_at=first.expires_at,
        )


def test_unknown_revoke_persists_tombstone_until_launch_ttl() -> None:
    service, store, _ = make_service()
    lease_id = uuid4()
    reference = f"remote-launch:{uuid4()}"

    service.revoke_launch(launch_reference=reference, lease_id=lease_id)
    tombstone = store.get_launch(reference)
    assert tombstone is not None
    assert tombstone.state.value == "REVOKED"

    with pytest.raises(GatewayError, match="conflicts"):
        service.issue_launch(
            connection_id="conn-1",
            lease_id=lease_id,
            launch_reference=reference,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    tombstone.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    issued = service.issue_launch(
        connection_id="conn-1",
        lease_id=lease_id,
        launch_reference=reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    assert issued.state.value == "ISSUED"


def test_revoke_is_exactly_idempotent_but_wrong_lease_remains_conflict() -> None:
    service, store, _ = make_service()
    lease_id, reference = issue(service)

    service.revoke_launch(launch_reference=reference, lease_id=lease_id)
    service.revoke_launch(launch_reference=reference, lease_id=lease_id)
    revoked = store.get_launch(reference)
    assert revoked is not None
    assert revoked.state.value == "REVOKED"

    with pytest.raises(GatewayError) as error:
        service.revoke_launch(launch_reference=reference, lease_id=uuid4())
    assert error.value.status_code == 409
    assert error.value.code == "GUACAMOLE_SESSION_CONFLICT"


def test_revoke_reason_schema_accepts_housekeeping_and_rejects_unknown() -> None:
    request = RevokeRequest(
        lease_id=uuid4(),
        launch_reference="remote-launch:housekeeping",
        reason="NEW_SESSION_AFTER_DISCONNECT",
    )
    assert request.reason == "NEW_SESSION_AFTER_DISCONNECT"
    with pytest.raises(ValueError):
        RevokeRequest(
            lease_id=request.lease_id,
            launch_reference=request.launch_reference,
            reason="UNSAFE_REASON",
        )


def test_gateway_revoke_reason_enum_matches_versioned_contract_fixture() -> None:
    fixture = json.loads(
        (Path(__file__).parents[2] / "gateway" / "contracts" / "revoke-reasons.json").read_text(
            encoding="utf-8"
        )
    )

    assert fixture["contract"] == "remote-ops-guacamole-revoke-reason"
    assert fixture["version"] == "v1"
    assert fixture["reasons"] == [reason.value for reason in RevokeReason]
    assert len(fixture["reasons"]) == len(set(fixture["reasons"]))


def test_expired_issued_reference_cannot_be_reused() -> None:
    service, store, _ = make_service()
    lease_id, reference = issue(service)
    existing = store.get_launch(reference)
    assert existing is not None
    existing.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    with pytest.raises(GatewayError) as error:
        service.issue_launch(
            connection_id="conn-1",
            lease_id=lease_id,
            launch_reference=reference,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
    assert error.value.code == "GUACAMOLE_LAUNCH_EXPIRED"
    assert existing.state.value == "EXPIRED"


def test_redeem_commit_and_ticket_handoff_are_one_time_and_replayable() -> None:
    adapter = FakeGuacamoleAdapter("/guacamole/")
    service, store, control = make_service(adapter=adapter)
    lease_id, reference = issue(service)
    attempt = uuid4()
    redirect = service.redeem(
        launch_reference=reference, attempt_id=attempt, origin="https://ops.test"
    )
    assert redirect.location == "/v1/browser/handoff"
    assert len(control.authorizations) == 1
    assert len(control.commits) == 1
    location = service.consume_ticket(
        raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session
    )
    assert location == "/guacamole/"
    replay = service.consume_ticket(
        raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session
    )
    assert replay == location
    assert len(adapter.calls) == 1
    # Retry of the same attempt derives the same opaque ticket and browser cookie;
    # the persisted store contains only digests.
    retry = service.redeem(
        launch_reference=reference, attempt_id=attempt, origin="https://ops.test"
    )
    assert retry.ticket == redirect.ticket
    assert retry.browser_session == redirect.browser_session
    assert len(control.authorizations) == 1
    assert store.find_ticket_by_attempt(attempt, Operation.INITIAL_REDEEM.value) is not None


def test_same_attempt_uniqueness_race_recovers_the_winner_ticket() -> None:
    store = CollisionStore()
    service, _, control = make_custom_service(store)
    _, reference = issue(service)

    redirect = service.redeem(
        launch_reference=reference, attempt_id=uuid4(), origin="https://ops.test"
    )

    assert redirect.location == "/v1/browser/handoff"
    assert len(control.authorizations) == 1
    assert len(control.commits) == 1


def test_commit_local_persistence_failure_is_recoverable() -> None:
    store = FlakyCommitStore()
    service, _, control = make_custom_service(store)
    _, reference = issue(service)
    attempt = uuid4()

    with pytest.raises(RuntimeError, match="local persistence"):
        service.redeem(launch_reference=reference, attempt_id=attempt, origin="https://ops.test")

    retry = service.redeem(
        launch_reference=reference, attempt_id=attempt, origin="https://ops.test"
    )
    assert retry.location == "/v1/browser/handoff"
    assert len(control.authorizations) == 1
    assert len(control.commits) == 2


def test_handoff_must_be_the_fixed_guacamole_path() -> None:
    service, _, _ = make_custom_service(MemoryStore(), adapter=InvalidHandoffAdapter())
    _, reference = issue(service)
    redirect = service.redeem(
        launch_reference=reference, attempt_id=uuid4(), origin="https://ops.test"
    )

    with pytest.raises(GatewayError) as error:
        service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    assert error.value.code == "GUACAMOLE_UNAVAILABLE"


def test_commit_response_must_match_the_pending_claim() -> None:
    control = MismatchedCommitControl()
    service, store, _ = make_custom_service(MemoryStore(), control=control)
    _, reference = issue(service)

    with pytest.raises(GatewayError) as error:
        service.redeem(launch_reference=reference, attempt_id=uuid4(), origin="https://ops.test")

    assert error.value.code == "GUACAMOLE_SESSION_CONFLICT"
    ticket = next(iter(store.tickets.values()))
    assert ticket.state.value == "PENDING"


@pytest.mark.parametrize(
    "control",
    [
        InvalidAuthorizeControl(lease_status="RELEASED"),
        InvalidAuthorizeControl(expired=True),
    ],
    ids=["lease-status", "expired"],
)
def test_authorize_response_must_bind_lease_and_expiry(control: InvalidAuthorizeControl) -> None:
    service, _, _ = make_custom_service(MemoryStore(), control=control)
    _, reference = issue(service)

    with pytest.raises(GatewayError) as error:
        service.redeem(launch_reference=reference, attempt_id=uuid4(), origin="https://ops.test")
    assert error.value.code == "GUACAMOLE_SESSION_CONFLICT"


def test_redeem_origin_and_missing_cookie_fail_closed() -> None:
    service, _, _ = make_service()
    _, reference = issue(service)
    with pytest.raises(GatewayError) as origin_error:
        service.redeem(launch_reference=reference, attempt_id=uuid4(), origin="https://evil.test")
    assert origin_error.value.code == "BROWSER_ORIGIN_FORBIDDEN"
    with pytest.raises(GatewayError) as cookie_error:
        service.reconnect(browser_cookie=None, attempt_id=uuid4(), origin="https://ops.test")
    assert cookie_error.value.code == "GUACAMOLE_SESSION_CONFLICT"


def test_event_outbox_is_idempotent_and_disconnect_waits_for_connect() -> None:
    service, store, control = make_service()
    lease_id, reference = issue(service)
    session_id = "tunnel-1"
    connect = ConnectEvent(
        lease_id=lease_id,
        connection_id="conn-1",
        launch_reference=reference,
        guacamole_session_id=session_id,
    )
    first = service.receive_connect(connect)
    second = service.receive_connect(connect)
    assert first.event_id == second.event_id
    disconnect = service.receive_disconnect(
        DisconnectEvent(
            lease_id=lease_id, guacamole_session_id=session_id, disconnect_reason="client"
        )
    )
    assert disconnect.predecessor_key == first.event_key
    worker = EventWorker(service.settings, store, control)
    worker.run_once()
    worker.run_once()
    assert [item["event_type"] for item in control.events] == ["connect", "disconnect"]
    assert {event.status for event in store.all_events()} == {EventState.DELIVERED}


def test_disconnect_arriving_before_connect_waits_for_the_connect_event() -> None:
    service, store, control = make_service()
    lease_id, reference = issue(service)
    disconnect = service.receive_disconnect(
        DisconnectEvent(lease_id=lease_id, guacamole_session_id="tunnel-first")
    )
    worker = EventWorker(service.settings, store, control)
    assert worker.run_once() is None
    service.receive_connect(
        ConnectEvent(
            lease_id=lease_id,
            connection_id="conn-1",
            launch_reference=reference,
            guacamole_session_id="tunnel-first",
        )
    )
    worker.run_once()
    worker.run_once()
    assert [item["event_type"] for item in control.events] == ["connect", "disconnect"]
    assert store.events[disconnect.event_key].status == EventState.DELIVERED


def test_disconnect_queued_before_revoke_does_not_wait_for_revoked_connect() -> None:
    """A validated close queued before revoke must still reach the worker."""

    service, store, control = make_custom_service(
        MemoryStore(), adapter=FakeGuacamoleAdapter()
    )
    lease_id, reference = issue(service)
    redirect = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="queued-before-revoke",
        disconnect_reason="server",
    )
    assert disconnect.predecessor_key == pending_connect_key(
        lease_id, "queued-before-revoke", ticket_digest=digest(redirect.ticket)
    )

    service.revoke_launch(
        launch_reference=reference,
        lease_id=lease_id,
        reason="FORCE_RELEASED",
    )

    worker = EventWorker(service.settings, store, control)
    delivered = worker.run_once()

    assert delivered is not None
    assert delivered.event_type == "disconnect"
    assert store.events[disconnect.event_key].status == EventState.DELIVERED
    assert [item["event_type"] for item in control.events] == ["disconnect"]


def test_disconnect_queued_before_ticket_revoke_does_not_wait_for_connect() -> None:
    """A ticket-only revoke fences its already-authenticated terminal close."""

    service, store, control = make_custom_service(
        MemoryStore(), adapter=FakeGuacamoleAdapter()
    )
    lease_id, reference = issue(service)
    redirect = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="queued-before-ticket-revoke",
        disconnect_reason="server",
    )
    assert disconnect.predecessor_key == pending_connect_key(
        lease_id, "queued-before-ticket-revoke", ticket_digest=digest(redirect.ticket)
    )

    store.revoke_ticket(digest(redirect.ticket))
    launch = store.get_launch(reference)
    assert launch is not None and launch.state == LaunchState.ISSUED

    worker = EventWorker(service.settings, store, control)
    delivered = worker.run_once()

    assert delivered is not None
    assert delivered.event_type == "disconnect"
    assert store.events[disconnect.event_key].status == EventState.DELIVERED
    assert [item["event_type"] for item in control.events] == ["disconnect"]


def test_ticket_revoked_terminal_disconnect_fences_later_connect() -> None:
    """A later connect cannot reopen a tunnel after a ticket-only close."""

    service, store, control = make_custom_service(
        MemoryStore(), adapter=FakeGuacamoleAdapter()
    )
    lease_id, reference = issue(service)
    first = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=first.ticket, browser_cookie=first.browser_session)
    second = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=second.ticket, browser_cookie=second.browser_session)

    tunnel = "terminal-fence-tunnel"
    disconnect = service.extension_event(
        raw_ticket=second.ticket,
        browser_session=second.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    assert disconnect.predecessor_key == pending_connect_key(
        lease_id, tunnel, ticket_digest=digest(second.ticket)
    )
    store.revoke_ticket(digest(second.ticket))
    worker = EventWorker(service.settings, store, control)
    delivered = worker.run_once()
    assert delivered is not None and delivered.event_id == disconnect.event_id
    assert store.events[disconnect.event_key].predecessor_key is None

    with pytest.raises(GatewayError) as error:
        service.extension_event(
            raw_ticket=first.ticket,
            browser_session=first.browser_session,
            event_type="connect",
            guacamole_session_id=tunnel,
        )
    assert error.value.code == "GUACAMOLE_SESSION_CONFLICT"
    assert error.value.diagnostic_reason == "TERMINAL_DISCONNECT_ORDER"
    assert [item["event_type"] for item in control.events] == ["disconnect"]


def test_disconnect_first_without_revoke_allows_later_connect_and_disconnect() -> None:
    """An ordinary pending close still permits its delayed connect witness."""

    service, store, control = make_custom_service(
        MemoryStore(), adapter=FakeGuacamoleAdapter()
    )
    lease_id, reference = issue(service)
    redirect = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    tunnel = "normal|delayed-connect-tunnel"

    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    worker = EventWorker(service.settings, store, control)
    assert worker.run_once() is None

    connect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id=tunnel,
    )
    assert worker.run_once() is not None
    assert worker.run_once() is not None
    assert store.events[connect.event_key].status == EventState.DELIVERED
    assert store.events[disconnect.event_key].status == EventState.DELIVERED
    assert [item["event_type"] for item in control.events] == ["connect", "disconnect"]


def test_pending_connect_marker_round_trips_pipe_and_legacy_forms() -> None:
    lease_id = uuid4()
    session_id = "legacy|session|with|pipes"
    ticket_digest = "a" * 64

    marker = pending_connect_key(lease_id, session_id, ticket_digest=ticket_digest)
    assert len(marker.encode("utf-8")) < 768
    assert session_id not in marker
    assert parse_pending_connect_key(marker) is None
    assert parse_pending_connect_key(
        marker, guacamole_session_id=session_id
    ) == (lease_id, session_id, ticket_digest)

    legacy = f"connect-pending|{lease_id}|{session_id}"
    assert parse_pending_connect_key(legacy, guacamole_session_id=session_id) == (
        lease_id,
        session_id,
        None,
    )
    legacy_bound = f"{legacy}|ticket={ticket_digest}"
    assert parse_pending_connect_key(legacy_bound) is None
    assert parse_pending_connect_key(
        legacy_bound, guacamole_session_id=session_id
    ) == (lease_id, session_id, ticket_digest)


def test_pending_connect_marker_bounds_utf8_session_length() -> None:
    marker = pending_connect_key(uuid4(), "中" * 255, ticket_digest="b" * 64)
    assert len(marker.encode("utf-8")) < 768
    assert "中" not in marker
    assert parse_pending_connect_key(marker, guacamole_session_id="中" * 255) is not None


def test_memory_legacy_pipe_marker_allows_delayed_connect() -> None:
    service, store, control = make_service()
    lease_id, reference = issue(service)
    tunnel = "legacy|pipe-tunnel"
    disconnect = service.receive_disconnect(
        DisconnectEvent(
            lease_id=lease_id,
            guacamole_session_id=tunnel,
            disconnect_reason="server",
        )
    )
    store.events[disconnect.event_key].predecessor_key = (
        f"connect-pending|{lease_id}|{tunnel}"
    )
    service.receive_connect(
        ConnectEvent(
            lease_id=lease_id,
            connection_id="conn-legacy-pipe",
            launch_reference=reference,
            guacamole_session_id=tunnel,
        )
    )

    worker = EventWorker(service.settings, store, control)
    assert worker.run_once() is not None
    assert worker.run_once() is not None
    assert store.events[disconnect.event_key].status == EventState.DELIVERED
    assert [item["event_type"] for item in control.events] == ["connect", "disconnect"]


def test_ticket_revoke_only_fences_the_exact_disconnect_ticket() -> None:
    """An unrelated revoked ticket from the same launch cannot bypass ordering."""

    service, store, control = make_custom_service(
        MemoryStore(), adapter=FakeGuacamoleAdapter()
    )
    lease_id, reference = issue(service)
    first = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=first.ticket, browser_cookie=first.browser_session)
    second = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=second.ticket, browser_cookie=second.browser_session)

    store.revoke_ticket(digest(first.ticket))
    disconnect = service.extension_event(
        raw_ticket=second.ticket,
        browser_session=second.browser_session,
        event_type="disconnect",
        guacamole_session_id="ticket-identity-tunnel",
        disconnect_reason="server",
    )

    worker = EventWorker(service.settings, store, control)
    assert worker.run_once() is None
    assert store.events[disconnect.event_key].predecessor_key is not None

    store.revoke_ticket(digest(second.ticket))
    delivered = worker.run_once()
    assert delivered is not None
    assert delivered.event_id == disconnect.event_id
    assert [item["event_type"] for item in control.events] == ["disconnect"]


def test_legacy_session_ticket_suffix_is_not_mistaken_for_ticket_binding() -> None:
    """A legacy session suffix cannot authorize an unrelated revoked ticket."""

    service, store, control = make_custom_service(
        MemoryStore(), adapter=FakeGuacamoleAdapter()
    )
    lease_id, reference = issue(service)
    first = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=first.ticket, browser_cookie=first.browser_session)
    second = service.redeem(
        launch_reference=reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=second.ticket, browser_cookie=second.browser_session)

    tunnel = f"legacy-session|ticket={digest(second.ticket)}"
    disconnect = service.extension_event(
        raw_ticket=first.ticket,
        browser_session=first.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    store.events[disconnect.event_key].predecessor_key = (
        f"connect-pending|{lease_id}|{tunnel}"
    )
    store.revoke_ticket(digest(second.ticket))

    worker = EventWorker(service.settings, store, control)
    assert worker.run_once() is None
    assert store.events[disconnect.event_key].predecessor_key is not None


def test_event_payload_conflict_preserves_existing_event_state() -> None:
    service, store, _ = make_service()
    lease_id, reference = issue(service)
    event = ConnectEvent(
        lease_id=lease_id,
        connection_id="conn-1",
        launch_reference=reference,
        guacamole_session_id="tunnel-1",
    )
    first = service.receive_connect(event)
    conflict = ConnectEvent(
        lease_id=lease_id,
        connection_id="conn-2",
        launch_reference=reference,
        guacamole_session_id="tunnel-1",
    )
    with pytest.raises(GatewayError) as error:
        service.receive_connect(conflict)
    assert error.value.code == "EVENT_PAYLOAD_CONFLICT"
    assert store.events[first.event_key].status == EventState.DEAD_LETTER
    assert store.events[first.event_key].last_error_class == "EVENT_PAYLOAD_CONFLICT"


def test_event_payload_conflict_does_not_rewrite_delivered_terminal_state() -> None:
    service, store, control = make_service()
    lease_id, reference = issue(service)
    event = service.receive_connect(
        ConnectEvent(
            lease_id=lease_id,
            connection_id="conn-1",
            launch_reference=reference,
            guacamole_session_id="tunnel-terminal",
        )
    )
    worker = EventWorker(service.settings, store, control)
    worker.run_once()
    with pytest.raises(GatewayError, match="conflicts"):
        service.receive_connect(
            ConnectEvent(
                lease_id=lease_id,
                connection_id="conn-2",
                launch_reference=reference,
                guacamole_session_id="tunnel-terminal",
            )
        )
    assert store.events[event.event_key].status == EventState.DEAD_LETTER
    assert store.events[event.event_key].last_error_class == "EVENT_PAYLOAD_CONFLICT"


def test_control_client_rejects_redirect_response() -> None:
    service, _, _ = make_service()

    def redirecting_opener(*args: object, **kwargs: object) -> NoReturn:
        del args, kwargs
        raise HTTPError("https://api.test/api", 302, "redirect", Message(), None)

    client = ControlClient(service.settings, opener=redirecting_opener)
    with pytest.raises(GatewayError) as error:
        client.authorize(
            lease_id=uuid4(),
            launch_reference="remote-launch:test",
            redeem_attempt_id=uuid4(),
            operation=Operation.INITIAL_REDEEM,
        )
    assert error.value.code == "CONTROL_API_REDIRECT"


def test_control_client_marks_known_transfer_context_failure_as_lease_scoped() -> None:
    service, _, _ = make_service()

    def lease_failure_opener(*args: object, **kwargs: object) -> NoReturn:
        del args, kwargs
        body = json.dumps(
            {"error": {"code": "GUACAMOLE_BROWSER_SESSION_REVOKED"}}
        ).encode("utf-8")
        raise HTTPError(
            "https://api.test/api/v1/guacamole/transfer-status",
            409,
            "lease unsafe",
            Message(),
            io.BytesIO(body),
        )

    client = ControlClient(
        service.settings, opener=cast(Callable[..., HTTPResponse], lease_failure_opener)
    )
    with pytest.raises(GatewayError) as error:
        client.transfer_status(lease_id=uuid4(), launch_reference="remote-launch:test")
    assert error.value.code == "GUACAMOLE_BROWSER_SESSION_REVOKED"
    assert error.value.failure_scope == "LEASE"


def test_control_client_preserves_only_scoped_transfer_start_presence() -> None:
    service, _, _ = make_service()

    def audit_presence_opener(request: Request, **kwargs: object) -> NoReturn:
        del kwargs
        body = json.dumps({"error": {"code": START_PRESENT}}).encode("utf-8")
        raise HTTPError(request.full_url, 409, "audit presence", Message(), io.BytesIO(body))

    client = ControlClient(service.settings, opener=audit_presence_opener)
    with pytest.raises(GatewayError) as audit:
        client.send_event(event_type="transfer", payload={"status": "STARTED"})
    assert audit.value.code == START_PRESENT
    assert audit.value.status_code == 409
    with pytest.raises(GatewayError) as unrelated:
        client.send_event(event_type="connect", payload={})
    assert unrelated.value.code == "CONTROL_API_UNAVAILABLE"


@pytest.mark.parametrize(
    "event_type,version,status,backend_code,expected_code",
    [
        ("disconnect", "v1", 409, "GUACAMOLE_REVOKE_PENDING", "GUACAMOLE_REVOKE_PENDING"),
        ("disconnect", None, 409, "GUACAMOLE_REVOKE_PENDING", "CONTROL_API_UNAVAILABLE"),
        ("connect", "v1", 409, "GUACAMOLE_REVOKE_PENDING", "CONTROL_API_UNAVAILABLE"),
        ("disconnect", "v1", 404, "GUACAMOLE_REVOKE_PENDING", "CONTROL_API_UNAVAILABLE"),
        ("disconnect", "v1", 409, "EVENT_PAYLOAD_CONFLICT", "EVENT_PAYLOAD_CONFLICT"),
    ],
)
def test_control_client_preserves_only_exact_v1_disconnect_revoke_pending(
    event_type, version, status, backend_code, expected_code,
) -> None:
    service, _, _ = make_service()

    def opener(request: Request, **kwargs: object) -> NoReturn:
        del kwargs
        body = json.dumps({"error": {"code": backend_code}}).encode()
        raise HTTPError(request.full_url, status, "control reply", Message(), io.BytesIO(body))

    payload = {"canonicalization_version": version} if version else {}
    client = ControlClient(service.settings, opener=opener)
    with pytest.raises(GatewayError) as error:
        client.send_event(event_type=event_type, payload=payload)
    assert (error.value.code, error.value.status_code) == (expected_code, status)


def test_sql_outbox_restart_sends_the_persisted_canonical_bytes(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway.db').as_posix()}"
    settings = make_service()[0].settings
    first_store = SqlAlchemyStore(database_url)
    first_store.initialize_schema()
    first_service = GatewayService(
        settings,
        store=first_store,
        control=FakeControl(),
        adapter=FakeGuacamoleAdapter(),
    )
    event = first_service.receive_connect(
        ConnectEvent(
            lease_id=uuid4(),
            connection_id="conn-restart",
            launch_reference="remote-launch:restart",
            guacamole_session_id="tunnel-restart",
        )
    )

    restarted_store = SqlAlchemyStore(database_url)
    recovered = restarted_store.claim_event(
        owner="restarted-worker",
        now=datetime.now(timezone.utc),
        lease_seconds=30,
    )
    assert recovered is not None
    assert recovered.event_id == event.event_id
    assert recovered.body_sha256 == hashlib.sha256(canonical_json_bytes(recovered.body)).hexdigest()

    captured: dict[str, bytes] = {}

    class Response:
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            del args

        def read(self, _limit: int) -> bytes:
            return b"{}"

    def opener(request: Request, *, timeout: float) -> Response:
        del timeout
        body = request.data
        assert body is not None
        captured["body"] = cast(bytes, body)
        return Response()

    ControlClient(settings, opener=cast(Callable[..., HTTPResponse], opener)).send_event(
        event_type=recovered.event_type,
        payload=recovered.body,
    )
    assert captured["body"] == canonical_json_bytes(recovered.body)


def test_sql_launch_tombstone_and_expiry_rules_match_memory_store(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-launches.db').as_posix()}"
    settings = make_service()[0].settings
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service = GatewayService(
        settings,
        store=store,
        control=FakeControl(),
        adapter=FakeGuacamoleAdapter(),
    )
    lease_id = uuid4()
    reference = f"remote-launch:{uuid4()}"

    service.revoke_launch(launch_reference=reference, lease_id=lease_id)
    with pytest.raises(GatewayError, match="conflicts"):
        service.issue_launch(
            connection_id="conn-1",
            lease_id=lease_id,
            launch_reference=reference,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
    with store.sessions() as session:
        row = session.get(LaunchRow, reference)
        assert row is not None
        row.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        session.commit()
    issued = service.issue_launch(
        connection_id="conn-1",
        lease_id=lease_id,
        launch_reference=reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    assert issued.state.value == "ISSUED"

    issued_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="conn-2",
        lease_id=lease_id,
        launch_reference=issued_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    with store.sessions() as session:
        row = session.get(LaunchRow, issued_reference)
        assert row is not None
        row.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        session.commit()
    with pytest.raises(GatewayError, match="expired"):
        service.issue_launch(
            connection_id="conn-2",
            lease_id=lease_id,
            launch_reference=issued_reference,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
    assert store.get_launch(issued_reference).state.value == "EXPIRED"  # type: ignore[union-attr]


def test_worker_retries_transient_failure_without_new_event_id() -> None:
    service, store, control = make_service()
    lease_id, reference = issue(service)
    event = service.receive_connect(
        ConnectEvent(
            lease_id=lease_id,
            connection_id="conn-1",
            launch_reference=reference,
            guacamole_session_id="tunnel-1",
        )
    )
    control.fail_events = 1
    worker = EventWorker(service.settings, store, control)
    now = datetime.now(timezone.utc)
    worker.run_once(now=now)
    assert store.events[event.event_key].status == EventState.RETRYABLE
    worker.run_once(now=now + timedelta(seconds=2))
    assert store.events[event.event_key].status == EventState.DELIVERED
    assert store.events[event.event_key].event_id == event.event_id


def test_worker_retries_request_timeout_without_new_event_id() -> None:
    service, store, control = make_service()
    lease_id, reference = issue(service)
    event = service.receive_connect(
        ConnectEvent(
            lease_id=lease_id,
            connection_id="conn-1",
            launch_reference=reference,
            guacamole_session_id="tunnel-timeout",
        )
    )
    control.fail_events = 1
    control.fail_event_status = 408
    worker = EventWorker(service.settings, store, control)
    now = datetime.now(timezone.utc)
    worker.run_once(now=now)
    assert store.events[event.event_key].status == EventState.RETRYABLE


def test_expired_worker_cannot_overwrite_new_event_owner() -> None:
    service, store, _ = make_service()
    lease_id, reference = issue(service)
    event = service.receive_connect(
        ConnectEvent(
            lease_id=lease_id,
            connection_id="conn-1",
            launch_reference=reference,
            guacamole_session_id="tunnel-1",
        )
    )
    now = datetime.now(timezone.utc)
    first = store.claim_event(owner="worker-1", now=now, lease_seconds=5)
    assert first is not None
    second = store.claim_event(owner="worker-2", now=now + timedelta(seconds=6), lease_seconds=5)
    assert second is not None
    store.mark_delivered(second.event_id, now=now + timedelta(seconds=6), owner="worker-2")
    store.mark_dead_letter(second.event_id, error_class="stale", owner="worker-1")
    assert store.events[event.event_key].status == EventState.DELIVERED
