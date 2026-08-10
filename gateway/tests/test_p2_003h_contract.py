from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl, SecretStr

# ``app.main`` constructs its default application at import time.  Keep that
# construction deterministic without loading a company .env file.
os.environ.setdefault("GATEWAY_DATABASE_URL", "mysql+pymysql://gateway:secret@mysql:3306/gateway")
os.environ.setdefault("GATEWAY_API_BASE_URL", "https://api.test")
os.environ.setdefault("GATEWAY_GATEWAY_KEY", "gateway-secret-test-01")
os.environ.setdefault("GATEWAY_CONTROL_KEY", "control-secret-test-02")
os.environ.setdefault("GATEWAY_EVENT_KEY", "event-secret-test-03")

from app.adapters import FakeGuacamoleAdapter  # noqa: E402
from app.client import EventSendResult  # noqa: E402
from app.config import Settings  # noqa: E402
from app.errors import GatewayError  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas import AuthorizeResponse, CommitResponse, Operation  # noqa: E402
from app.security import digest  # noqa: E402
from app.service import GatewayService  # noqa: E402
from app.store import MemoryStore, utcnow  # noqa: E402


class _Control:
    def authorize(
        self,
        *,
        lease_id: UUID,
        launch_reference: str,
        redeem_attempt_id: UUID,
        operation: Operation,
    ) -> AuthorizeResponse:
        del redeem_attempt_id
        now = datetime.now(timezone.utc)
        return AuthorizeResponse(
            authorization_id=uuid4(),
            lease_id=lease_id,
            launch_reference=launch_reference,
            operation=operation,
            lease_status="LEASED" if operation == Operation.INITIAL_REDEEM else "DISCONNECTED",
            expires_at=now + timedelta(minutes=5),
            claim_expires_at=now + timedelta(seconds=30),
        )

    def commit(
        self,
        *,
        authorization_id: UUID,
        lease_id: UUID,
        launch_reference: str,
        browser_session_digest: str,
    ) -> CommitResponse:
        del browser_session_digest
        return CommitResponse(
            authorization_id=authorization_id,
            lease_id=lease_id,
            launch_reference=launch_reference,
            status="COMMITTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    def send_event(self, *, event_type: str, payload: dict[str, object]) -> EventSendResult:
        del event_type, payload
        return EventSendResult(status_code=200)


class _ReasonStore(MemoryStore):
    def __init__(self) -> None:
        super().__init__()
        self.reasons: list[str] = []

    def revoke_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        expires_at: datetime,
        reason: str,
    ) -> None:
        self.reasons.append(reason)
        super().revoke_launch(
            launch_reference=launch_reference,
            lease_id=lease_id,
            expires_at=expires_at,
            reason=reason,
        )


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": SecretStr("mysql+pymysql://gateway:secret@mysql:3306/gateway"),
        "api_base_url": AnyHttpUrl("https://api.test"),
        "gateway_key": SecretStr("gateway-secret-test-01"),
        "control_key": SecretStr("control-secret-test-02"),
        "event_key": SecretStr("event-secret-test-03"),
        "browser_allowed_origins": [AnyHttpUrl("https://ops.test")],
        "handoff_allowed_paths": ["/guacamole/"],
        "browser_cookie_secure": False,
    }
    values.update(overrides)
    return Settings(**values)


def _service(*, store: MemoryStore | None = None, **settings_overrides: object):
    configured_store = store or MemoryStore()
    settings = _settings(**settings_overrides)
    service = GatewayService(
        settings,
        store=configured_store,
        control=_Control(),
        adapter=FakeGuacamoleAdapter("/guacamole/"),
    )
    return service, configured_store


def _issue(service: GatewayService, *, minutes: int = 5) -> tuple[UUID, str]:
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="synthetic-connection",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=minutes),
    )
    return lease_id, launch_reference


@pytest.mark.parametrize("reason", ["LEASE_RELEASED", "LEASE_EXPIRED", "FORCE_RELEASED"])
def test_revoke_reason_reaches_gateway_service_and_http_store(reason: str) -> None:
    store = _ReasonStore()
    service, _ = _service(store=store)
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"

    response = client.post(
        "/v1/launches/revoke",
        json={
            "lease_id": str(lease_id),
            "launch_reference": launch_reference,
            "reason": reason,
        },
        headers={"X-Remote-Ops-Gateway-Key": service.settings.gateway_key.get_secret_value()},
    )

    assert response.status_code == 200
    assert response.json() == {"launch_reference": launch_reference, "status": "REVOKED"}
    assert store.reasons == [reason]


def test_ticket_expiration_is_enforced_after_configured_ttl() -> None:
    service, store = _service(browser_ticket_ttl_seconds=120)
    _lease_id, launch_reference = _issue(service)
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    ticket = store.find_ticket(digest(redirect.ticket))
    assert ticket is not None
    ticket.expires_at = utcnow() - timedelta(seconds=1)

    with pytest.raises(GatewayError) as error:
        service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    assert error.value.code == "GUACAMOLE_LAUNCH_EXPIRED"


def test_ticket_cookie_response_header_uses_configured_ttl_and_reconnect_reissues_it() -> None:
    service, _store = _service(browser_ticket_ttl_seconds=120)
    _lease_id, launch_reference = _issue(service)
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application)

    redeemed = client.post(
        "/v1/browser/redeem",
        json={"launch_reference": launch_reference, "redeem_attempt_id": str(uuid4())},
        headers={"Origin": "https://ops.test"},
        follow_redirects=False,
    )
    assert redeemed.status_code == 303
    assert any(
        "remote_ops_guacamole_ticket=" in value and "Max-Age=120" in value
        for value in redeemed.headers.get_list("set-cookie")
    )

    handoff = client.get("/v1/browser/handoff", follow_redirects=False)
    assert handoff.status_code == 303
    reconnected = client.post(
        "/v1/browser/sessions/reconnect",
        json={"reconnect_attempt_id": str(uuid4())},
        headers={"Origin": "https://ops.test"},
        follow_redirects=False,
    )
    assert reconnected.status_code == 303
    assert any(
        "remote_ops_guacamole_ticket=" in value and "Max-Age=120" in value
        for value in reconnected.headers.get_list("set-cookie")
    )
