from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import AnyHttpUrl, SecretStr

from app.adapters import FakeGuacamoleAdapter
from app.config import Settings
from app.schemas import TransferStatusResponse
from app.security import digest
from app.service import GatewayService
from app.store import LaunchState, TicketState

CATALOG_DIGEST = "a" * 64


class _StatusControl:
    def authorize(self, *, lease_id, launch_reference, redeem_attempt_id, operation):
        from app.schemas import AuthorizeResponse

        del redeem_attempt_id
        return AuthorizeResponse(
            authorization_id=uuid4(),
            lease_id=lease_id,
            launch_reference=launch_reference,
            operation=operation,
            lease_status="LEASED" if operation.value == "INITIAL_REDEEM" else "DISCONNECTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            connected_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            claim_expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )

    def commit(
        self, *, authorization_id, lease_id, launch_reference, browser_session_digest
    ):
        from app.schemas import CommitResponse

        del browser_session_digest
        return CommitResponse(
            authorization_id=authorization_id,
            lease_id=lease_id,
            launch_reference=launch_reference,
            status="COMMITTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    def transfer_status(self, *, lease_id: UUID, launch_reference: str) -> TransferStatusResponse:
        del lease_id, launch_reference
        return TransferStatusResponse(
            contract_version="v1",
            scope="GLOBAL",
            kill_switch_enabled=False,
            state_version=3,
            lease_transfer_allowed=True,
            lease_status="IN_USE",
            reason_code="OK",
            observed_at=datetime.now(timezone.utc),
        )


def _connected_context():
    settings = Settings(
        database_url=SecretStr("sqlite://"),
        api_base_url=AnyHttpUrl("https://api.test"),
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
        extension_key=SecretStr("extension-secret-test-04"),
        browser_transport_mode="https",
        browser_allowed_origins=[AnyHttpUrl("https://ops.test")],
        handoff_allowed_paths=["/guacamole/"],
    )
    from app.store import MemoryStore

    store = MemoryStore()
    control = _StatusControl()
    service = GatewayService(
        settings,
        store=store,
        control=control,
        adapter=FakeGuacamoleAdapter("/guacamole/"),
    )
    lease_id = uuid4()
    reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection",
        lease_id=lease_id,
        launch_reference=reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    return service, store, lease_id, reference, redirect


def test_transfer_status_accepts_consumed_ticket_and_does_not_use_launch_ttl() -> None:
    service, store, lease_id, reference, redirect = _connected_context()
    launch = store.get_launch(reference)
    assert launch is not None
    launch.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)

    status = service.extension_transfer_status(
        raw_ticket=redirect.ticket, browser_session=redirect.browser_session
    )

    assert status.lease_transfer_allowed is True
    assert status.scope == "GLOBAL"
    assert lease_id == launch.lease_id


def test_connected_browser_session_uses_connected_lifetime_not_handoff_ttl() -> None:
    service, store, _lease_id, reference, redirect = _connected_context()
    launch = store.get_launch(reference)
    session = store.find_session_by_digest(digest(redirect.browser_session))
    assert launch is not None
    assert session is not None

    # A consumed CONNECTED session must outlive the one-time handoff window.
    # The current implementation uses the launch expiry for both values, so
    # this assertion is intentionally RED until the connected boundary is
    # carried by the authorize response.
    assert session.expires_at > launch.expires_at + timedelta(seconds=30)


def test_lease_unsafe_transfer_status_is_typed_instead_of_raised() -> None:
    service, store, lease_id, reference, redirect = _connected_context()
    service.revoke_launch(launch_reference=reference, lease_id=lease_id)
    launch = store.get_launch(reference)
    assert launch is not None and launch.state == LaunchState.REVOKED

    status = service.extension_transfer_status(
        raw_ticket=redirect.ticket, browser_session=redirect.browser_session
    )

    assert status.scope == "LEASE"
    assert status.lease_transfer_allowed is False


def test_revoked_launch_is_typed_lease_unsafe_before_control_call() -> None:
    service, store, lease_id, reference, redirect = _connected_context()
    service.revoke_launch(launch_reference=reference, lease_id=lease_id)
    launch = store.get_launch(reference)
    assert launch is not None and launch.state == LaunchState.REVOKED

    status = service.extension_transfer_status(
        raw_ticket=redirect.ticket, browser_session=redirect.browser_session
    )

    assert status.scope == "LEASE"
    assert status.reason_code == "GUACAMOLE_LAUNCH_NOT_ACTIVE"


def test_inactive_browser_session_is_typed_as_lease_unsafe() -> None:
    service, store, _lease_id, reference, redirect = _connected_context()
    session = store.find_session_by_digest(digest(redirect.browser_session))
    assert session is not None
    session.active = False

    status = service.extension_transfer_status(
        raw_ticket=redirect.ticket, browser_session=redirect.browser_session
    )

    assert status.scope == "LEASE"
    assert status.reason_code == "GUACAMOLE_BROWSER_SESSION_REVOKED"
    assert store.get_launch(reference) is not None


def test_revoked_ticket_is_typed_as_lease_unsafe_for_transfer_status() -> None:
    service, store, _lease_id, _reference, redirect = _connected_context()
    store.revoke_ticket(digest(redirect.ticket))
    ticket = store.find_ticket(digest(redirect.ticket))
    assert ticket is not None and ticket.state == TicketState.REVOKED

    status = service.extension_transfer_status(
        raw_ticket=redirect.ticket, browser_session=redirect.browser_session
    )

    assert status.scope == "LEASE"
    assert status.reason_code == "GUACAMOLE_BROWSER_SESSION_REVOKED"
