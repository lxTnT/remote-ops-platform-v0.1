from __future__ import annotations

import json
import os
from copy import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import Request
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

CATALOG_DIGEST = "a" * 64
_REVOKE_REASONS = json.loads(
    (Path(__file__).parents[2] / "gateway" / "contracts" / "revoke-reasons.json").read_text(
        encoding="utf-8"
    )
)["reasons"]


class _Control:
    def __init__(self, *, initial_lease_status: str = "LEASED") -> None:
        self.initial_lease_status = initial_lease_status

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
            lease_status=(
                self.initial_lease_status
                if operation == Operation.INITIAL_REDEEM
                else "DISCONNECTED"
            ),
            expires_at=now + timedelta(minutes=5),
            connected_expires_at=now + timedelta(hours=1),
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
        "extension_key": SecretStr("extension-secret-test-04"),
        "browser_transport_mode": "https",
        "browser_allowed_origins": [AnyHttpUrl("https://ops.test")],
        "handoff_allowed_paths": ["/guacamole/"],
    }
    values.update(overrides)
    return Settings(**values)


def _service(
    *,
    store: MemoryStore | None = None,
    control: _Control | None = None,
    **settings_overrides: object,
):
    configured_store = store or MemoryStore()
    settings = _settings(**settings_overrides)
    service = GatewayService(
        settings,
        store=configured_store,
        control=control or _Control(),
        adapter=FakeGuacamoleAdapter("/guacamole/"),
    )
    return service, configured_store


def test_initial_redeem_accepts_a_fresh_disconnected_lease_status() -> None:
    service, _store = _service(control=_Control(initial_lease_status="DISCONNECTED"))
    _lease_id, launch_reference = _issue(service)

    redirected = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )

    assert redirected.location == "/v1/browser/handoff"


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


@pytest.mark.parametrize(
    "reason",
    _REVOKE_REASONS,
)
def test_revoke_reason_reaches_gateway_service_and_http_store(reason: str) -> None:
    store = _ReasonStore()
    service, _ = _service(store=store)
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application, base_url="https://testserver")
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
    client = TestClient(application, base_url="https://testserver")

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
    assert any(
        "remote_ops_guacamole_ticket=" in value and "Secure" in value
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


def test_http_ticket_cookie_response_omits_secure_but_keeps_cookie_contract() -> None:
    service, _store = _service(
        browser_transport_mode="http",
        browser_allowed_origins=[AnyHttpUrl("http://ops.test")],
    )
    _lease_id, launch_reference = _issue(service)
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application, base_url="http://testserver")

    redeemed = client.post(
        "/v1/browser/redeem",
        json={"launch_reference": launch_reference, "redeem_attempt_id": str(uuid4())},
        headers={"Origin": "http://ops.test"},
        follow_redirects=False,
    )

    assert redeemed.status_code == 303
    set_cookie = "\n".join(redeemed.headers.get_list("set-cookie"))
    assert "HttpOnly" in set_cookie
    assert "SameSite=strict" in set_cookie
    assert "Path=/" in set_cookie
    assert "Secure" not in set_cookie


def test_new_redeem_rotates_legacy_guacamole_cookie_paths_before_extension_connect() -> None:
    """A same-browser Lease-B handoff must not submit a legacy path cookie first."""

    service, _store = _service(browser_ticket_ttl_seconds=120)
    _first_lease_id, first_reference = _issue(service)
    application = create_app(service.settings, configured_service=service)

    @application.get("/guacamole/")
    def guacamole_cookie_probe(request: Request) -> dict[str, str]:
        return {"cookie": request.headers.get("cookie", "")}

    client = TestClient(application, base_url="https://testserver")

    first = client.post(
        "/v1/browser/redeem",
        json={"launch_reference": first_reference, "redeem_attempt_id": str(uuid4())},
        headers={"Origin": "https://ops.test"},
        follow_redirects=False,
    )
    assert first.status_code == 303
    first_ticket = client.cookies.get("remote_ops_guacamole_ticket")
    first_session = client.cookies.get("remote_ops_browser_session")
    assert first_ticket and first_session
    assert client.get("/v1/browser/handoff", follow_redirects=False).status_code == 303
    service.revoke_launch(
        launch_reference=first_reference,
        lease_id=_first_lease_id,
    )

    _second_lease_id, second_reference = _issue(service)
    # Simulate a legacy package that left a more-specific cookie path behind.
    root_cookie = next(
        cookie
        for cookie in client.cookies.jar
        if cookie.name == service.settings.guacamole_ticket_cookie_name and cookie.path == "/"
    )
    legacy_cookie = copy(root_cookie)
    legacy_cookie.path = "/guacamole"
    legacy_cookie.value = first_ticket
    client.cookies.jar.set_cookie(legacy_cookie)
    legacy_path_request = client.get("/guacamole/")
    assert legacy_path_request.status_code == 200
    assert first_ticket in legacy_path_request.json()["cookie"]
    second = client.post(
        "/v1/browser/redeem",
        json={"launch_reference": second_reference, "redeem_attempt_id": str(uuid4())},
        headers={"Origin": "https://ops.test"},
        follow_redirects=False,
    )
    assert second.status_code == 303
    set_cookie = "\n".join(second.headers.get_list("set-cookie"))
    assert (
        f'{service.settings.guacamole_ticket_cookie_name}="";' in set_cookie
        and "Path=/guacamole" in set_cookie
    )
    fresh_ticket = client.cookies.get(service.settings.guacamole_ticket_cookie_name, path="/")
    assert fresh_ticket and fresh_ticket != first_ticket
    fresh_path_request = client.get("/guacamole/")
    assert fresh_path_request.status_code == 200
    assert fresh_ticket in fresh_path_request.json()["cookie"]
    assert first_ticket not in fresh_path_request.json()["cookie"]
    assert client.get("/v1/browser/handoff", follow_redirects=False).status_code == 303
    stale_extension = client.post(
        "/v1/extension/redeem",
        json={
            "browser_ticket": first_ticket,
            "browser_session": first_session,
            "catalog_digest": CATALOG_DIGEST,
        },
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )
    assert stale_extension.status_code == 409
    extension = client.post(
        "/v1/extension/redeem",
        json={
            "browser_ticket": client.cookies.get(
                service.settings.guacamole_ticket_cookie_name, path="/"
            ),
            "browser_session": client.cookies.get(service.settings.browser_cookie_name, path="/"),
            "catalog_digest": CATALOG_DIGEST,
        },
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )
    assert extension.status_code == 200, extension.text


def test_revoke_request_accepts_user_disconnect_without_widening_other_reasons() -> None:
    service, _store = _service()
    lease_id, launch_reference = _issue(service)
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application, base_url="https://testserver")
    response = client.post(
        "/v1/launches/revoke",
        json={
            "lease_id": str(lease_id),
            "launch_reference": launch_reference,
            "reason": "USER_DISCONNECT",
        },
        headers={"X-Remote-Ops-Gateway-Key": service.settings.gateway_key.get_secret_value()},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "REVOKED"


def test_revoke_http_is_idempotent_only_for_same_lease_and_reference() -> None:
    service, _store = _service()
    lease_id, launch_reference = _issue(service)
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application, base_url="https://testserver")
    headers = {"X-Remote-Ops-Gateway-Key": service.settings.gateway_key.get_secret_value()}
    payload = {
        "lease_id": str(lease_id),
        "launch_reference": launch_reference,
        "reason": "LEASE_RELEASED",
    }

    first = client.post("/v1/launches/revoke", json=payload, headers=headers)
    replay = client.post("/v1/launches/revoke", json=payload, headers=headers)
    wrong_lease = client.post(
        "/v1/launches/revoke",
        json={**payload, "lease_id": str(uuid4())},
        headers=headers,
    )
    malformed = client.post(
        "/v1/launches/revoke",
        json={"lease_id": str(lease_id), "launch_reference": launch_reference},
        headers=headers,
    )
    strict_other_route = client.post(
        "/v1/launches",
        json={},
        headers=headers,
    )

    assert first.status_code == 200
    assert replay.status_code == 200
    assert wrong_lease.status_code == 409
    assert malformed.status_code == 409
    assert strict_other_route.status_code == 422


@pytest.mark.parametrize("launch_reference", ["", "   ", "\t\n"])
def test_revoke_http_rejects_empty_or_whitespace_launch_reference(
    launch_reference: str,
) -> None:
    service, _store = _service()
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application, base_url="https://testserver")
    response = client.post(
        "/v1/launches/revoke",
        json={
            "lease_id": str(uuid4()),
            "launch_reference": launch_reference,
            "reason": "LEASE_RELEASED",
        },
        headers={"X-Remote-Ops-Gateway-Key": service.settings.gateway_key.get_secret_value()},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "GUACAMOLE_SESSION_CONFLICT"
    assert response.json()["error"]["message"] == "Guacamole session conflicts"
