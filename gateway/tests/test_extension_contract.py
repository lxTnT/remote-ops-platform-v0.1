from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl, SecretStr

from app.adapters import FakeGuacamoleAdapter
from app.client import EventSendResult
from app.config import Settings
from app.schemas import AuthorizeResponse, CommitResponse, Operation
from app.service import GatewayService
from app.store import MemoryStore

# ``app.main`` exposes the production ASGI application and therefore reads its
# runtime settings at import time.  Keep this seam test self-contained with
# synthetic values; no company configuration is loaded by the test process.
os.environ.setdefault("GATEWAY_DATABASE_URL", "mysql+pymysql://gateway:secret@mysql:3306/gateway")
os.environ.setdefault("GATEWAY_API_BASE_URL", "https://api.test")
os.environ.setdefault("GATEWAY_GATEWAY_KEY", "gateway-secret-test-01")
os.environ.setdefault("GATEWAY_CONTROL_KEY", "control-secret-test-02")
os.environ.setdefault("GATEWAY_EVENT_KEY", "event-secret-test-03")
os.environ.setdefault("GATEWAY_EXTENSION_KEY", "extension-secret-test-04")

from app.main import create_app  # noqa: E402

CATALOG_DIGEST = "a" * 64


class _Control:
    def authorize(
        self,
        *,
        lease_id,
        launch_reference,
        redeem_attempt_id,
        operation,
    ) -> AuthorizeResponse:
        del redeem_attempt_id
        return AuthorizeResponse(
            authorization_id=uuid4(),
            lease_id=lease_id,
            launch_reference=launch_reference,
            operation=operation,
            lease_status="LEASED" if operation == Operation.INITIAL_REDEEM else "DISCONNECTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            claim_expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )

    def commit(
        self,
        *,
        authorization_id,
        lease_id,
        launch_reference,
        browser_session_digest,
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


def make_extension_service() -> tuple[GatewayService, MemoryStore]:
    settings = Settings(
        database_url=SecretStr("mysql+pymysql://gateway:secret@mysql:3306/gateway"),
        api_base_url=AnyHttpUrl("https://api.test"),
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
        extension_key=SecretStr("extension-secret-test-04"),
        browser_allowed_origins=[AnyHttpUrl("https://ops.test")],
        handoff_allowed_paths=["/guacamole/"],
        browser_cookie_secure=False,
    )
    store = MemoryStore()
    return GatewayService(
        settings,
        store=store,
        control=_Control(),
        adapter=FakeGuacamoleAdapter("/guacamole/"),
    ), store


def _issued_service() -> tuple[GatewayService, object, object, str, str]:
    service, store = make_extension_service()
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-01",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    return service, store, None, str(lease_id), launch_reference


def test_extension_redeem_returns_only_the_server_side_connection_mapping() -> None:
    service, _store, _control, lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    result = service.extension_redeem(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        catalog_digest=CATALOG_DIGEST,
    )

    assert result.connection_id == "workspace-connection-01"
    assert str(result.lease_id) == lease_id
    assert result.launch_reference == launch_reference
    assert result.operation == "INITIAL_REDEEM"
    assert not hasattr(result, "hostname")
    assert not hasattr(result, "password")
    replay = service.extension_redeem(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        catalog_digest=CATALOG_DIGEST,
    )
    assert replay == result


def test_extension_redeem_rejects_wrong_browser_session() -> None:
    service, _store, _control, _lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    with_service_error = None
    try:
        service.extension_redeem(
            raw_ticket=redirect.ticket,
            browser_session="wrong-session",
            catalog_digest=CATALOG_DIGEST,
        )
    except Exception as error:  # noqa: BLE001 - assert the public error code below
        with_service_error = error
    assert getattr(with_service_error, "code", None) == "GUACAMOLE_SESSION_CONFLICT"


def test_extension_redeem_rejects_catalog_changed_after_launch() -> None:
    service, _store, _control, _lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    with pytest.raises(Exception) as caught:
        service.extension_redeem(
            raw_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            catalog_digest="b" * 64,
        )
    assert getattr(caught.value, "code", None) == "GUACAMOLE_CATALOG_BINDING_MISMATCH"


def test_extension_event_is_authenticated_and_idempotent_at_http_seam() -> None:
    service, _store, _control, _lease_id, launch_reference = _issued_service()
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application)
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    payload = {
        "browser_ticket": redirect.ticket,
        "browser_session": redirect.browser_session,
        "event_type": "connect",
        "guacamole_session_id": "tunnel-extension-01",
    }
    denied = client.post("/v1/extension/events", json=payload)
    assert denied.status_code == 401
    assert denied.json()["error"]["code"] == "GUACAMOLE_EXTENSION_UNAUTHORIZED"

    accepted = client.post(
        "/v1/extension/events",
        json=payload,
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "READY"

    replayed = client.post(
        "/v1/extension/events",
        json=payload,
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )
    assert replayed.status_code == 200
    assert replayed.json()["event_id"] == accepted.json()["event_id"]


def test_extension_redeem_http_response_is_authenticated_and_narrow() -> None:
    service, _store, _control, _lease_id, launch_reference = _issued_service()
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application)
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    payload = {
        "browser_ticket": redirect.ticket,
        "browser_session": redirect.browser_session,
        "catalog_digest": CATALOG_DIGEST,
    }
    response = client.post(
        "/v1/extension/redeem",
        json=payload,
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )
    assert response.status_code == 200
    assert set(response.json()) == {
        "connection_id",
        "lease_id",
        "launch_reference",
        "operation",
        "expires_at",
    }


def test_extension_disconnect_uses_the_same_ticket_mapping_and_deduplicates() -> None:
    service, _store, _control, _lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="tunnel-extension-02",
    )
    first = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="tunnel-extension-02",
        disconnect_reason="network",
    )
    replay = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="tunnel-extension-02",
        disconnect_reason="network",
    )
    assert first.event_id == replay.event_id
    assert first.predecessor_key is not None


def test_browser_ticket_uses_cookie_only_fixed_handoff_for_the_extension() -> None:
    service, _store, _control, _lease_id, launch_reference = _issued_service()
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application)
    redeem = client.post(
        "/v1/browser/redeem",
        json={"launch_reference": launch_reference, "redeem_attempt_id": str(uuid4())},
        headers={"Origin": "https://ops.test"},
        follow_redirects=False,
    )
    assert redeem.status_code == 303
    assert redeem.headers["location"] == "/v1/browser/handoff"
    set_cookie = redeem.headers["set-cookie"]
    assert "remote_ops_guacamole_ticket=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=strict" in set_cookie
    assert "Path=/" in set_cookie
    assert "remote_ops_guacamole_ticket" not in redeem.headers["location"]
    response = client.get("/v1/browser/handoff", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/guacamole/"
