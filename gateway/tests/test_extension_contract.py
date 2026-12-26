from __future__ import annotations

import hashlib
import io
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl, SecretStr
from sqlalchemy import select, text

from app.adapters import FakeGuacamoleAdapter
from app.client import ControlClient, EventSendResult
from app.config import Settings
from app.errors import GatewayError
from app.models import BrowserSessionRow, BrowserTicketRow, EventRow
from app.schemas import (
    AuthorizeResponse,
    CommitResponse,
    ConnectEvent,
    DisconnectEvent,
    ExtensionTransferEventRequest,
    Operation,
    TransferStatusResponse,
)
from app.security import digest
from app.service import EventWorker, GatewayService, GatewayStore
from app.sql_store import SqlAlchemyStore
from app.store import (
    BrowserSession,
    BrowserTicket,
    EventState,
    LaunchState,
    MemoryStore,
    OutboxEvent,
    pending_connect_key,
)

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
            connected_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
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


def make_extension_service(
    store: GatewayStore | None = None,
    *,
    database_url: str = "mysql+pymysql://gateway:secret@mysql:3306/gateway",
) -> tuple[GatewayService, GatewayStore]:
    settings = Settings(
        database_url=SecretStr(database_url),
        api_base_url=AnyHttpUrl("https://api.test"),
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
        extension_key=SecretStr("extension-secret-test-04"),
        browser_transport_mode="https",
        browser_allowed_origins=[AnyHttpUrl("https://ops.test")],
        handoff_allowed_paths=["/guacamole/"],
    )
    store = store or MemoryStore()
    return GatewayService(
        settings,
        store=store,
        control=_Control(),
        adapter=FakeGuacamoleAdapter("/guacamole/"),
    ), store


def _issued_service(*, tracking: bool = False) -> tuple[GatewayService, object, object, str, str]:
    service, store = make_extension_service()
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-01",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
        collaboration_tracking=tracking,
    )
    return service, store, None, str(lease_id), launch_reference


class _RevokingStore(MemoryStore):
    """Flip the ticket between service preflight and atomic persistence."""

    def enqueue_extension_event(self, event, *, ticket_digest):  # type: ignore[no-untyped-def]
        self.revoke_ticket(ticket_digest)
        return super().enqueue_extension_event(event, ticket_digest=ticket_digest)


class _DeactivatingStore(MemoryStore):
    """Deactivate the browser session between service preflight and insert."""

    def enqueue_extension_event(self, event, *, ticket_digest):  # type: ignore[no-untyped-def]
        ticket = self.tickets[ticket_digest]
        self.deactivate_session(ticket.session_id)
        return super().enqueue_extension_event(event, ticket_digest=ticket_digest)


class _DeactivatingSqlStore(SqlAlchemyStore):
    """Same race seam for the production SQL persistence path."""

    def enqueue_extension_event(self, event, *, ticket_digest):  # type: ignore[no-untyped-def]
        ticket = self.find_ticket(ticket_digest)
        assert ticket is not None
        self.deactivate_session(ticket.session_id)
        return super().enqueue_extension_event(event, ticket_digest=ticket_digest)


class _MysqlLockConflictSession:
    """Small SQL seam double for the deterministic lock classification test."""

    def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        del args, kwargs

    def __enter__(self):  # type: ignore[no-untyped-def]
        return self

    def __exit__(self, *args):  # type: ignore[no-untyped-def]
        del args

    def get_bind(self):  # type: ignore[no-untyped-def]
        return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))

    def close(self) -> None:
        return None

    def scalar(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        del args, kwargs
        return 0


class _MysqlLockConflictConnection:
    dialect = SimpleNamespace(name="mysql")

    def scalar(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        del args, kwargs
        return 0

    def rollback(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def close(self) -> None:
        return None


class _MysqlLockConflictEngine:
    def connect(self):  # type: ignore[no-untyped-def]
        return _MysqlLockConflictConnection()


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


@pytest.mark.parametrize("tracking", [False, True])
def test_legacy_redeem_only_discloses_immutable_opt_in(tracking: bool) -> None:
    service, _store, _control, lease_id, launch_reference = _issued_service(tracking=tracking)
    launch = service.store.get_launch(launch_reference)
    assert launch is not None and launch.collaboration_tracking is tracking
    with pytest.raises(GatewayError, match="context conflicts|session conflicts"):
        service.issue_launch(
            connection_id=launch.connection_id,
            lease_id=UUID(lease_id),
            launch_reference=launch_reference,
            expires_at=launch.expires_at,
            catalog_digest=CATALOG_DIGEST,
            collaboration_tracking=not tracking,
        )
    redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    client = TestClient(create_app(service.settings, configured_service=service))
    response = client.post(
        "/v1/extension/redeem",
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
        json={
            "browser_ticket": redirect.ticket,
            "browser_session": redirect.browser_session,
            "catalog_digest": CATALOG_DIGEST,
        },
    )
    assert response.status_code == 200
    assert response.json().get("collaboration_tracking") is (True if tracking else None)


def test_transfer_status_http_adapter_normalizes_service_base_model() -> None:
    """The real HTTP seam must adapt the service's base response explicitly."""

    service, _store, _control, _lease_id, _launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=_launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.extension_transfer_status = lambda **_: TransferStatusResponse(  # type: ignore[method-assign]
        contract_version="v1",
        scope="GLOBAL",
        kill_switch_enabled=False,
        state_version=7,
        lease_transfer_allowed=True,
        lease_status="IN_USE",
        reason_code="OK",
        observed_at=datetime.now(timezone.utc),
    )
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )

    response = client.post(
        "/v1/extension/transfer-status",
        json={
            "browser_ticket": redirect.ticket,
            "browser_session": redirect.browser_session,
        },
        headers={
            "X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()
        },
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {
        "contract_version",
        "scope",
        "kill_switch_enabled",
        "state_version",
        "lease_transfer_allowed",
        "lease_status",
        "reason_code",
        "observed_at",
    }
    assert body["contract_version"] == "v1"
    assert body["scope"] == "GLOBAL"
    assert body["kill_switch_enabled"] is False
    assert body["state_version"] == 7
    assert body["lease_transfer_allowed"] is True
    assert body["lease_status"] == "IN_USE"
    assert body["reason_code"] == "OK"
    datetime.fromisoformat(body["observed_at"].replace("Z", "+00:00"))


def test_transfer_status_http_adapter_preserves_lease_scoped_denial() -> None:
    service, _store, _control, _lease_id, _launch_reference = _issued_service()
    service.extension_transfer_status = lambda **_: TransferStatusResponse(  # type: ignore[method-assign]
        contract_version="v1",
        scope="LEASE",
        kill_switch_enabled=False,
        state_version=7,
        lease_transfer_allowed=False,
        lease_status="UNKNOWN",
        reason_code="GUACAMOLE_BROWSER_SESSION_REVOKED",
        observed_at=datetime.now(timezone.utc),
    )
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )

    response = client.post(
        "/v1/extension/transfer-status",
        json={"browser_ticket": "ticket-redacted", "browser_session": "session-redacted"},
        headers={
            "X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "LEASE"
    assert body["lease_transfer_allowed"] is False
    assert body["reason_code"] == "GUACAMOLE_BROWSER_SESSION_REVOKED"


def test_transfer_status_http_adapter_rejects_missing_backend_contract_fields() -> None:
    service, _store, _control, _lease_id, _launch_reference = _issued_service()
    service.extension_transfer_status = lambda **_: cast(  # type: ignore[method-assign]
        TransferStatusResponse,
        {
            "contract_version": "v1",
            "scope": "GLOBAL",
            "kill_switch_enabled": False,
            "state_version": 7,
            "lease_transfer_allowed": True,
            "lease_status": "IN_USE",
            "reason_code": "OK",
        },
    )
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )

    response = client.post(
        "/v1/extension/transfer-status",
        json={"browser_ticket": "ticket-redacted", "browser_session": "session-redacted"},
        headers={
            "X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()
        },
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CONTROL_API_VERSION_MISMATCH"


def test_mysql_event_lock_conflict_is_retryable_and_redacted() -> None:
    store = SqlAlchemyStore("sqlite+pysqlite:///:memory:")
    store.engine = _MysqlLockConflictEngine()  # type: ignore[assignment]
    store.sessions = _MysqlLockConflictSession  # type: ignore[method-assign,assignment]
    event = OutboxEvent(
        event_id=uuid4(),
        event_key="disconnect|lease|tunnel",
        event_type="disconnect",
        lease_id=uuid4(),
        launch_reference="remote-launch:redacted",
        guacamole_session_id="tunnel-redacted",
        body={"event_type": "disconnect"},
        body_sha256="a" * 64,
    )

    with pytest.raises(GatewayError) as error:
        store.enqueue_extension_event(event, ticket_digest="b" * 64)

    assert error.value.code == "EVENT_LOCK_CONFLICT"
    assert error.value.status_code == 503
    assert error.value.diagnostic_reason == "EVENT_LOCK_CONFLICT"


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
    client = TestClient(application, base_url="https://testserver")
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
    client = TestClient(application, base_url="https://testserver")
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
    assert response.json()["endpoint_contract"] == "live-v1"
    assert set(response.json()) == {
        "endpoint_contract",
        "connection_id",
        "lease_id",
        "launch_reference",
        "operation",
        "expires_at",
        "file_upload_enabled",
        "file_download_enabled",
        "file_transfer_label",
        "file_transfer_drive_name",
        "file_transfer_drive_path",
        "file_transfer_create_drive_path",
        "file_transfer_kill_switch_enabled",
    }


@pytest.mark.parametrize("reconnect", [False, True])
def test_open_endpoint_requires_current_scope_and_does_not_cache(monkeypatch, reconnect):
    service, store, _, lease_id, reference = _issued_service()
    redirect = service.redeem(
        launch_reference=reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    if reconnect:
        redirect = service.reconnect(
            browser_cookie=redirect.browser_session, attempt_id=uuid4(), origin="https://ops.test"
        )
        service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    ticket = store.find_ticket(digest(redirect.ticket))
    path = "/v1/extension/guest-endpoint"
    client = TestClient(create_app(service.settings, configured_service=service))
    header = {"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()}
    body = {
        "browser_ticket": redirect.ticket,
        "browser_session": redirect.browser_session,
        "request_id": str(uuid4()),
        "connection_id": "workspace-connection-01",
        "launch_reference": reference,
        "lease_id": lease_id,
        "catalog_digest": CATALOG_DIGEST,
    }
    calls = []
    decision = {"mode": "AUTO", "hostname": "172.22.41.29"}
    revoke = False

    def upstream(request, timeout):
        assert request.full_url == "https://api.test/api/v1/guacamole/guest-endpoint"
        assert request.get_header("X-guacamole-control-key") == "control-secret-test-02"
        assert timeout == 8
        params = json.loads(request.data)
        assert params == {
            "request_id": body["request_id"],
            "connection_id": body["connection_id"],
            "lease_id": lease_id,
            "catalog_digest": CATALOG_DIGEST,
            "browser_session_digest": digest(redirect.browser_session),
            "authorization_id": str(ticket.authorization_id),
            "operation": "RECONNECT" if reconnect else "INITIAL_REDEEM",
            "launch_reference": reference,
        }
        calls.append(params)
        if revoke:
            store.revoke_ticket(digest(redirect.ticket))
        return io.BytesIO(json.dumps({
            "request_id": params["request_id"], "lease_id": lease_id,
            "connection_id": params["connection_id"],
            "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=12)).isoformat(),
            **decision,
        }).encode())

    monkeypatch.setattr(service, "control", ControlClient(service.settings, opener=upstream))
    assert client.post(path, json=body).status_code == 401
    for disagreement in (
        {"hostname": "192.0.2.77"}, {"connection_id": "different"}, {"lease_id": str(uuid4())},
        {"browser_session": "mismatch"}, {"catalog_digest": "f" * 64}, {"launch_reference": "old"},
    ):
        failed = client.post(path, json={**body, **disagreement}, headers=header)
        assert failed.status_code in {409, 422}
    assert not calls
    service.settings.hospital_access_enforced = True
    monkeypatch.setattr(service.control, "hospital_access_permitted", lambda **kwargs: False)
    assert client.post(path, json=body, headers=header).status_code == 409
    assert not calls
    monkeypatch.setattr(service.control, "hospital_access_permitted", lambda **kwargs: True)
    for mode, host in (("AUTO", "172.22.41.29"), ("AUTO", "172.22.41.77"), ("MANUAL", "")):
        body["request_id"] = str(uuid4())
        decision = {"mode": mode, "hostname": host}
        response = client.post(path, json=body, headers=header)
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        assert response.json()["hostname"] == host and response.json()["mode"] == mode
    assert len(calls) == 3
    for invalid in (
        {"hostname": "169.254.100.5"}, {"hostname": "192.0.2.29"}, {"mode": "MANUAL"},
        {"hostname": ""}, {"request_id": str(uuid4())}, {"connection_id": "other"},
        {"expires_at": "2000-01-01T00:00:00Z"}, {"port": 445},
    ):
        decision = {"mode": "AUTO", "hostname": "172.22.41.29", **invalid}
        failed = client.post(path, json=body, headers=header)
        assert failed.status_code in {409, 503} and "hostname" not in failed.text
    decision = {"mode": "AUTO", "hostname": "172.22.41.29"}
    revoke = True
    assert client.post(path, json=body, headers=header).status_code == 409


def test_extension_transfer_event_persists_only_filename_digest() -> None:
    service, store, _control, lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    file_name_digest = hashlib.sha256(b"customer-secret.txt").hexdigest()
    event = service.extension_transfer_event(
        ExtensionTransferEventRequest(
            browser_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            guacamole_session_id="tunnel-transfer-01",
            transfer_id="transfer-01",
            direction="UPLOAD",
            status="STARTED",
            byte_count=0,
            extension="txt",
            reason_code="TRANSFER_STARTED",
            file_name_digest=file_name_digest,
        )
    )

    persisted = store.find_event(event.event_key)
    assert persisted is not None
    assert "file_name" not in persisted.body
    assert persisted.body["file_name_digest"] == file_name_digest
    assert len(str(persisted.body["file_name_digest"])) == 64
    assert str(UUID(lease_id)) == persisted.body["lease_id"]


def test_legacy_transfer_event_cannot_admit_a_tracked_launch() -> None:
    service, store, _control, _lease_id, launch_reference = _issued_service(tracking=True)
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    client = TestClient(create_app(service.settings, configured_service=service))
    headers = {"X-Guacamole-Extension-Key": "extension-secret-test-04"}
    transport_id = str(uuid4())
    bindings = {
        "browser_ticket": redirect.ticket,
        "browser_session": redirect.browser_session,
    }
    response = client.post(
        "/v1/extension/transfer-events",
        headers=headers,
        json={
            **bindings,
            "guacamole_session_id": transport_id,
            "transfer_id": str(uuid4()),
            "direction": "UPLOAD",
            "status": "STARTED",
            "extension": "txt",
            "reason_code": "TRANSFER_STARTED",
            "file_name_digest": "a" * 64,
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "COLLABORATION_TRANSPORT_REQUIRED"
    assert not store.events
    partial_status = client.post(
        "/v1/extension/transfer-status",
        headers=headers,
        json={**bindings, "guacamole_session_id": transport_id},
    )
    assert partial_status.status_code == 422


def test_extension_transfer_ids_are_distinct_and_exact_replay_is_fail_closed() -> None:
    service, store, _control, _lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    def payload(
        transfer_id: str,
        session_id: str,
        file_digest: str,
        *,
        status: str = "STARTED",
        byte_count: int = 0,
        reason_code: str = "TRANSFER_STARTED",
    ):
        return ExtensionTransferEventRequest(
            browser_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            guacamole_session_id=session_id,
            transfer_id=transfer_id,
            direction="UPLOAD",
            status=status,
            byte_count=byte_count,
            extension="txt",
            reason_code=reason_code,
            file_name_digest=file_digest,
        )

    first_id = "11111111-1111-4111-8111-111111111111"
    second_id = "22222222-2222-4222-8222-222222222222"
    first_payload = payload(first_id, "tunnel-stream-zero-a", "a" * 64)
    second_payload = payload(second_id, "tunnel-stream-zero-b", "b" * 64)
    first = service.extension_transfer_event(first_payload)
    second = service.extension_transfer_event(second_payload)

    assert first.event_id != second.event_id
    assert first.event_key != second.event_key
    assert store.find_event(first.event_key) is first
    assert store.find_event(second.event_key) is second

    first_terminal = service.extension_transfer_event(
        payload(
            first_id,
            "tunnel-stream-zero-a",
            "a" * 64,
            status="COMPLETED",
            byte_count=2,
            reason_code="TRANSFER_COMPLETED",
        )
    )
    second_terminal = service.extension_transfer_event(
        payload(
            second_id,
            "tunnel-stream-zero-b",
            "b" * 64,
            status="COMPLETED",
            byte_count=3,
            reason_code="TRANSFER_COMPLETED",
        )
    )
    assert first_terminal.event_id != second_terminal.event_id
    assert first_terminal.event_key != second_terminal.event_key
    assert store.find_event(first_terminal.event_key) is first_terminal
    assert store.find_event(second_terminal.event_key) is second_terminal
    assert first_terminal.body["transfer_id"] == first_id
    assert second_terminal.body["transfer_id"] == second_id
    assert first_terminal.body["status"] == "COMPLETED"
    assert second_terminal.body["status"] == "COMPLETED"
    assert first.body["transfer_id"] == first_terminal.body["transfer_id"] == first_id
    assert second.body["transfer_id"] == second_terminal.body["transfer_id"] == second_id
    assert (
        first.body["guacamole_session_id"]
        == first_terminal.body["guacamole_session_id"]
        == "tunnel-stream-zero-a"
    )
    assert (
        second.body["guacamole_session_id"]
        == second_terminal.body["guacamole_session_id"]
        == "tunnel-stream-zero-b"
    )
    assert first.body["file_name_digest"] == first_terminal.body["file_name_digest"] == "a" * 64
    assert second.body["file_name_digest"] == second_terminal.body["file_name_digest"] == "b" * 64
    assert len(store.events) == 4
    assert {
        event.body["transfer_id"] for event in store.events.values()
    } == {first_id, second_id}

    replay = service.extension_transfer_event(payload(first_id, "tunnel-stream-zero-a", "a" * 64))
    assert replay.event_id == first.event_id
    assert len(store.events) == 4

    with pytest.raises(GatewayError) as conflict:
        service.extension_transfer_event(payload(first_id, "tunnel-stream-zero-b", "c" * 64))
    assert conflict.value.code == "EVENT_PAYLOAD_CONFLICT"
    assert conflict.value.status_code == 409
    assert store.events[first.event_key].last_error_class == "EVENT_PAYLOAD_CONFLICT"


def test_extension_event_rejection_logs_a_fixed_diagnostic_reason(caplog) -> None:
    """The public 409 remains stable while operators get a safe reason class."""

    service, _store, _control, _lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )

    caplog.set_level("WARNING", logger="app.errors")
    response = client.post(
        "/v1/extension/events",
        json={
            "browser_ticket": redirect.ticket,
            "browser_session": "wrong-session-redacted",
            "event_type": "connect",
            "guacamole_session_id": "tunnel-redacted",
            "disconnect_reason": "",
        },
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "GUACAMOLE_SESSION_CONFLICT"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message == "EXTENSION_EVENT_REJECTED reason=BROWSER_SESSION_MISMATCH"
        for message in messages
    )
    assert all(redirect.ticket not in message for message in messages)
    assert all(redirect.browser_session not in message for message in messages)


def test_extension_event_lock_conflict_logs_retryable_without_identifiers(caplog) -> None:
    service, _store, _control, _lease_id, _launch_reference = _issued_service()
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )
    tunnel_id = "lock-conflict-tunnel-redacted"

    def raise_lock_conflict(**_kwargs):
        raise GatewayError(
            "EVENT_LOCK_CONFLICT",
            "Gateway event persistence is temporarily unavailable",
            503,
            diagnostic_reason="EVENT_LOCK_CONFLICT",
        )

    service.extension_event = raise_lock_conflict  # type: ignore[method-assign]
    caplog.set_level("WARNING", logger="app.errors")
    response = client.post(
        "/v1/extension/events",
        json={
            "browser_ticket": "ticket-redacted",
            "browser_session": "session-redacted",
            "event_type": "disconnect",
            "guacamole_session_id": tunnel_id,
            "disconnect_reason": "server",
        },
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )

    assert response.status_code == 503
    messages = [record.getMessage() for record in caplog.records]
    assert "EXTENSION_EVENT_RETRYABLE reason=EVENT_LOCK_CONFLICT" in messages
    assert all("ticket-redacted" not in message for message in messages)
    assert all("session-redacted" not in message for message in messages)
    assert all(tunnel_id not in message for message in messages)


def test_extension_event_cross_lease_rejection_logs_tunnel_hash(caplog) -> None:
    """Cross-lease tunnel reuse stays 409 and logs only a short hash."""

    service, _store, _control, _first_lease_text, first_reference = _issued_service()
    second_lease = uuid4()
    second_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-02",
        lease_id=second_lease,
        launch_reference=second_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    first_redirect = service.redeem(
        launch_reference=first_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    second_redirect = service.redeem(
        launch_reference=second_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )
    headers = {"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()}
    tunnel_id = "cross-lease-tunnel-redacted"
    first = client.post(
        "/v1/extension/events",
        json={
            "browser_ticket": first_redirect.ticket,
            "browser_session": first_redirect.browser_session,
            "event_type": "connect",
            "guacamole_session_id": tunnel_id,
            "disconnect_reason": "",
        },
        headers=headers,
    )
    assert first.status_code == 200

    caplog.set_level("WARNING", logger="app.errors")
    second = client.post(
        "/v1/extension/events",
        json={
            "browser_ticket": second_redirect.ticket,
            "browser_session": second_redirect.browser_session,
            "event_type": "connect",
            "guacamole_session_id": tunnel_id,
            "disconnect_reason": "",
        },
        headers=headers,
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "GUACAMOLE_SESSION_CONFLICT"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message.startswith("EXTENSION_EVENT_REJECTED reason=CROSS_LEASE_TUNNEL ")
        for message in messages
    )
    assert all(tunnel_id not in message for message in messages)


def test_extension_event_before_handoff_logs_ticket_not_consumed(caplog) -> None:
    """A READY ticket cannot create a lifecycle event before handoff."""

    service, _store, _control, _lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )
    caplog.set_level("WARNING", logger="app.errors")
    response = client.post(
        "/v1/extension/events",
        json={
            "browser_ticket": redirect.ticket,
            "browser_session": redirect.browser_session,
            "event_type": "connect",
            "guacamole_session_id": "ticket-not-consumed-redacted",
            "disconnect_reason": "",
        },
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "GUACAMOLE_SESSION_CONFLICT"
    assert any(
        record.getMessage() == "EXTENSION_EVENT_REJECTED reason=TICKET_NOT_CONSUMED"
        for record in caplog.records
    )


def test_extension_event_with_missing_ticket_logs_ticket_not_found(caplog) -> None:
    """An unknown opaque ticket is classified without exposing its value."""

    service, _store, _control, _lease_id, _launch_reference = _issued_service()
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )
    caplog.set_level("WARNING", logger="app.errors")
    missing_ticket = "missing-ticket-redacted"
    response = client.post(
        "/v1/extension/events",
        json={
            "browser_ticket": missing_ticket,
            "browser_session": "missing-session-redacted",
            "event_type": "connect",
            "guacamole_session_id": "missing-ticket-tunnel-redacted",
            "disconnect_reason": "",
        },
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "GUACAMOLE_SESSION_CONFLICT"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message == "EXTENSION_EVENT_REJECTED reason=TICKET_NOT_FOUND" for message in messages
    )
    assert all(missing_ticket not in message for message in messages)


def test_extension_session_status_is_authenticated_narrow_and_tracks_revocation() -> None:
    service, _store, _control, lease_id, launch_reference = _issued_service()
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    payload = {
        "browser_ticket": redirect.ticket,
        "browser_session": redirect.browser_session,
    }

    denied = client.post("/v1/extension/session-status", json=payload)
    assert denied.status_code == 401

    headers = {"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()}
    active = client.post("/v1/extension/session-status", json=payload, headers=headers)
    assert active.status_code == 200
    assert active.json() == {"status": "ACTIVE"}

    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=UUID(lease_id),
        reason="FORCE_RELEASED",
    )
    revoked = client.post("/v1/extension/session-status", json=payload, headers=headers)
    assert revoked.status_code == 200
    assert revoked.json() == {"status": "REVOKED"}


def test_scoped_extension_redeem_and_live_poll_recheck_exact_launch(monkeypatch) -> None:
    service, _store, _control, lease_id, launch_reference = _issued_service()
    control = service.control
    service.settings.hospital_access_enforced = True
    calls = []
    permitted = True

    def permission(*, lease_id, launch_reference, browser_session_digest, authorization_id,
                   ticket_digest):
        calls.append(
            (lease_id, launch_reference, browser_session_digest, authorization_id, ticket_digest)
        )
        return permitted

    monkeypatch.setattr(control, "hospital_access_permitted", permission, raising=False)
    attempt_id = uuid4()
    redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=attempt_id, origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.extension_redeem(
        raw_ticket=redirect.ticket, browser_session=redirect.browser_session,
        catalog_digest=CATALOG_DIGEST,
    )
    session = {"raw_ticket": redirect.ticket, "browser_session": redirect.browser_session}
    assert service.extension_session_status(**session) == "ACTIVE"
    permitted = False
    assert service.extension_session_status(**session) == "REVOKED"
    ticket = service.store.find_ticket(digest(redirect.ticket))
    assert ticket is not None and ticket.authorization_id is not None
    assert calls == [
        (UUID(lease_id), launch_reference, digest(redirect.browser_session),
         ticket.authorization_id, ticket.ticket_digest)
    ] * 5
    with pytest.raises(GatewayError, match="Hospital access is unavailable"):
        service.redeem(
            launch_reference=launch_reference, attempt_id=attempt_id, origin="https://ops.test"
        )
    with pytest.raises(GatewayError, match="Hospital access is unavailable"):
        service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    with pytest.raises(GatewayError, match="Hospital access is unavailable"):
        service.extension_redeem(**session, catalog_digest=CATALOG_DIGEST)

    def unavailable(**_arguments):
        raise GatewayError("CONTROL_API_UNAVAILABLE", "synthetic unavailability", 503)

    monkeypatch.setattr(control, "hospital_access_permitted", unavailable)
    assert service.extension_session_status(**session) == "REVOKED"


def test_sql_store_revoke_deactivates_browser_session_atomically(tmp_path) -> None:
    """A revoked launch must make its durable browser session unusable.

    This assertion intentionally reads the production SQL store after the
    revoke transaction.  Checking only the launch state would miss the
    browser-session leak that lets a stale reconnect keep its session alive.
    """

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-revoke-session.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-revoke",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    session_before = store.find_session_by_digest(digest(redirect.browser_session))
    assert session_before is not None
    assert session_before.active is True

    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=lease_id,
        reason="FORCE_RELEASED",
    )

    session_after = store.find_session_by_digest(digest(redirect.browser_session))
    assert session_after is not None
    assert session_after.active is False
    ticket_after = store.find_ticket(digest(redirect.ticket))
    assert ticket_after is not None
    assert ticket_after.state.value == "REVOKED"
    store.engine.dispose()


def test_sql_store_revoke_allows_only_a_fresh_lease_session_after_release(tmp_path) -> None:
    """A new lease gets a new active session; the old cookie cannot reconnect."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-reconnect.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)

    old_lease = uuid4()
    old_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-old",
        lease_id=old_lease,
        launch_reference=old_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    old_redirect = service.redeem(
        launch_reference=old_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(
        raw_ticket=old_redirect.ticket,
        browser_cookie=old_redirect.browser_session,
    )
    service.revoke_launch(
        launch_reference=old_reference,
        lease_id=old_lease,
        reason="FORCE_RELEASED",
    )

    with pytest.raises(Exception) as old_reconnect:
        service.reconnect(
            browser_cookie=old_redirect.browser_session,
            attempt_id=uuid4(),
            origin="https://ops.test",
        )
    assert getattr(old_reconnect.value, "code", None) in {
        "GUACAMOLE_LAUNCH_EXPIRED",
        "GUACAMOLE_SESSION_CONFLICT",
    }

    new_lease = uuid4()
    new_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-new",
        lease_id=new_lease,
        launch_reference=new_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    new_redirect = service.redeem(
        launch_reference=new_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    assert new_redirect.browser_session != old_redirect.browser_session
    service.consume_ticket(
        raw_ticket=new_redirect.ticket,
        browser_cookie=new_redirect.browser_session,
    )
    assert (
        service.extension_session_status(
            raw_ticket=new_redirect.ticket,
            browser_session=new_redirect.browser_session,
        )
        == "ACTIVE"
    )
    assert store.find_session_by_digest(digest(new_redirect.browser_session)).active is True
    store.engine.dispose()


def test_sql_store_serializes_stale_session_creation_after_revoke(tmp_path) -> None:
    """A stale redeem cannot insert an active session after revoke wins the row lock."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-revoke-race.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-race",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    service.revoke_launch(launch_reference=launch_reference, lease_id=lease_id)

    session_id = uuid4()
    browser_session = BrowserSession(
        id=session_id,
        lease_id=lease_id,
        launch_reference=launch_reference,
        session_digest="c" * 64,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    ticket = BrowserTicket(
        id=uuid4(),
        session_id=session_id,
        launch_reference=launch_reference,
        ticket_digest="d" * 64,
        attempt_id=uuid4(),
        operation=Operation.INITIAL_REDEEM.value,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    with pytest.raises(Exception) as stale_create:
        store.create_session_and_ticket(browser_session, ticket)
    assert getattr(stale_create.value, "code", None) == "GUACAMOLE_LAUNCH_EXPIRED"
    assert store.get_session(session_id) is None
    store.engine.dispose()


def test_sql_store_reissue_cleans_legacy_active_session_after_expired_revoke(tmp_path) -> None:
    """Reissuing an expired tombstone cannot revive an old leaked cookie."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-reissue-cleanup.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    old_lease = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-legacy",
        lease_id=old_lease,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    old_redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(
        raw_ticket=old_redirect.ticket,
        browser_cookie=old_redirect.browser_session,
    )
    service.revoke_launch(launch_reference=launch_reference, lease_id=old_lease)

    # Model a session left active by a pre-r4 deployment, then age the
    # tombstone so the normal idempotent launch-reference reuse path runs.
    with store.sessions() as session:
        session.query(BrowserSessionRow).filter(
            BrowserSessionRow.launch_reference == launch_reference
        ).update({"active": 1})
        session.commit()
    tombstone = store.get_launch(launch_reference)
    assert tombstone is not None
    # Update through a SQL expression without relying on a private ORM row
    # outside the store's operation boundary.
    with store.engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE gateway_launches SET expires_at = '2000-01-01 00:00:00' "
            "WHERE launch_reference = ?",
            (launch_reference,),
        )

    new_lease = uuid4()
    service.issue_launch(
        connection_id="workspace-connection-reissued",
        lease_id=new_lease,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    old_session = store.find_session_by_digest(digest(old_redirect.browser_session))
    assert old_session is not None
    assert old_session.active is False
    store.engine.dispose()


def test_memory_reaper_expires_only_sessions_without_connect_fact() -> None:
    store = MemoryStore()
    now = datetime.now(timezone.utc)
    expired = BrowserSession(
        id=uuid4(),
        lease_id=uuid4(),
        launch_reference=f"remote-launch:{uuid4()}",
        session_digest="e" * 64,
        expires_at=now - timedelta(minutes=10),
        active=True,
    )
    connected = BrowserSession(
        id=uuid4(),
        lease_id=uuid4(),
        launch_reference=f"remote-launch:{uuid4()}",
        session_digest="f" * 64,
        expires_at=now - timedelta(minutes=10),
        active=True,
    )
    store.sessions[expired.id] = expired
    store.sessions[connected.id] = connected
    store.enqueue_event(
        OutboxEvent(
            event_id=uuid4(),
            event_key=f"connect|{connected.lease_id}|{connected.id}",
            event_type="connect",
            lease_id=connected.lease_id,
            launch_reference=connected.launch_reference,
            guacamole_session_id=str(connected.id),
            body={},
            body_sha256="a" * 64,
            status=EventState.DELIVERED,
            created_at=now - timedelta(minutes=10),
        )
    )

    assert store.reap_expired_unconnected_sessions(now=now, grace_seconds=60) == 1
    assert expired.active is False
    assert connected.active is True


def test_sql_reaper_expires_only_sessions_without_connect_fact(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-session-reaper.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    now = datetime.now(timezone.utc)
    expired_id = uuid4()
    connected_id = uuid4()
    expired_lease = uuid4()
    connected_lease = uuid4()
    with store.sessions() as session:
        session.add_all(
            [
                BrowserSessionRow(
                    id=expired_id,
                    lease_id=expired_lease,
                    launch_reference=f"remote-launch:{expired_id}",
                    session_digest="e" * 64,
                    expires_at=(now - timedelta(minutes=10)).replace(tzinfo=None),
                    active=1,
                    created_at=(now - timedelta(minutes=10)).replace(tzinfo=None),
                ),
                BrowserSessionRow(
                    id=connected_id,
                    lease_id=connected_lease,
                    launch_reference=f"remote-launch:{connected_id}",
                    session_digest="f" * 64,
                    expires_at=(now - timedelta(minutes=10)).replace(tzinfo=None),
                    active=1,
                    created_at=(now - timedelta(minutes=10)).replace(tzinfo=None),
                ),
            ]
        )
        session.add(
            EventRow(
                event_id=uuid4(),
                event_key=f"connect|{connected_lease}|{connected_id}",
                event_type="connect",
                lease_id=connected_lease,
                launch_reference=f"remote-launch:{connected_id}",
                guacamole_session_id=str(connected_id),
                body="{}",
                body_sha256="a" * 64,
                status=EventState.DELIVERED.value,
                next_attempt_at=(now - timedelta(minutes=10)).replace(tzinfo=None),
                created_at=(now - timedelta(minutes=10)).replace(tzinfo=None),
            )
        )
        session.commit()

    assert store.reap_expired_unconnected_sessions(now=now, grace_seconds=60) == 1
    with store.sessions() as session:
        assert session.get(BrowserSessionRow, expired_id).active == 0
        assert session.get(BrowserSessionRow, connected_id).active == 1
    store.engine.dispose()


@pytest.mark.skipif(
    os.getenv("RUN_GATEWAY_MYSQL_RUNTIME_TESTS") != "1",
    reason="live Gateway MySQL lifecycle probe is explicitly enabled",
)
def test_mysql_store_revoke_sets_browser_session_active_zero() -> None:
    """The same lifecycle assertion must run against the production MySQL engine."""

    database_url = os.environ["GATEWAY_RUNTIME_DATABASE_URL"]
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:mysql-{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-mysql-revoke",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.revoke_launch(launch_reference=launch_reference, lease_id=lease_id)

    persisted = store.find_session_by_digest(digest(redirect.browser_session))
    assert persisted is not None
    assert persisted.active is False
    store.engine.dispose()


@pytest.mark.skipif(
    os.getenv("RUN_GATEWAY_MYSQL_RUNTIME_TESTS") != "1",
    reason="live Gateway MySQL lock probe is explicitly enabled",
)
def test_mysql_store_lock_conflict_is_retryable_then_exactly_once() -> None:
    """A real advisory-lock collision is retryable and cannot duplicate a close."""

    database_url = os.environ["GATEWAY_RUNTIME_DATABASE_URL"]
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:mysql-lock-{uuid4()}"
    tunnel_id = f"mysql-lock-tunnel-{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-mysql-lock",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=lease_id,
        reason="FORCE_RELEASED",
    )

    lock_name = store._event_lock_name(tunnel_id)
    store._event_lock_timeout_seconds = 0
    try:
        with store.engine.connect() as lock_connection:
            acquired = lock_connection.scalar(
                text("SELECT GET_LOCK(:lock_name, 0)"), {"lock_name": lock_name}
            )
            assert acquired == 1
            with pytest.raises(GatewayError) as conflict:
                service.extension_event(
                    raw_ticket=redirect.ticket,
                    browser_session=redirect.browser_session,
                    event_type="disconnect",
                    guacamole_session_id=tunnel_id,
                    disconnect_reason="server",
                )
            assert conflict.value.code == "EVENT_LOCK_CONFLICT"
            assert conflict.value.status_code == 503
            assert conflict.value.diagnostic_reason == "EVENT_LOCK_CONFLICT"
            assert lock_connection.scalar(
                text("SELECT RELEASE_LOCK(:lock_name)"), {"lock_name": lock_name}
            ) == 1

        # Keep a second physical connection checked out while the successful
        # persistence call runs.  The advisory lock must be released on the
        # connection that acquired it, not on a connection returned to the
        # pool after the ORM transaction commits.
        with store.engine.connect() as second_connection:
            accepted = service.extension_event(
                raw_ticket=redirect.ticket,
                browser_session=redirect.browser_session,
                event_type="disconnect",
                guacamole_session_id=tunnel_id,
                disconnect_reason="server",
            )
            assert second_connection.scalar(
                text("SELECT GET_LOCK(:lock_name, 0)"), {"lock_name": lock_name}
            ) == 1
            assert second_connection.scalar(
                text("SELECT RELEASE_LOCK(:lock_name)"), {"lock_name": lock_name}
            ) == 1
            with store.sessions() as inspection:
                rows_before_replay = inspection.scalars(
                    select(EventRow).where(EventRow.event_key == accepted.event_key)
                ).all()
            assert len(rows_before_replay) == 1
            replay = service.extension_event(
                raw_ticket=redirect.ticket,
                browser_session=redirect.browser_session,
                event_type="disconnect",
                guacamole_session_id=tunnel_id,
                disconnect_reason="server",
            )
            assert accepted.event_id == replay.event_id
        with store.sessions() as session:
            rows = session.scalars(
                select(EventRow).where(EventRow.event_key == accepted.event_key)
            ).all()
        assert len(rows) == 1
        assert rows[0].predecessor_key is None
    finally:
        store.engine.dispose()


def test_extension_session_status_remains_active_after_launch_authorization_ttl() -> None:
    service, store, _control, _lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    launch = store.get_launch(launch_reference)
    assert launch is not None
    launch.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)

    status = service.extension_session_status(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
    )

    assert status == "ACTIVE"


def test_extension_session_status_treats_unknown_mapping_as_expired() -> None:
    service, _store, _control, _lease_id, _launch_reference = _issued_service()
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )
    response = client.post(
        "/v1/extension/session-status",
        json={
            "browser_ticket": "unknown-ticket-redacted",
            "browser_session": "unknown-session-redacted",
        },
        headers={"X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "EXPIRED"}


def test_sql_store_browser_handoff_allows_extension_ticket_redeem(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-extension-redeem.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-01",
        lease_id=uuid4(),
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )

    try:
        browser_redeem = client.post(
            "/v1/browser/redeem",
            json={"launch_reference": launch_reference, "redeem_attempt_id": str(uuid4())},
            headers={"Origin": "https://ops.test"},
            follow_redirects=False,
        )
        assert browser_redeem.status_code == 303
        handoff = client.get("/v1/browser/handoff", follow_redirects=False)
        assert handoff.status_code == 303

        extension_redeem = client.post(
            "/v1/extension/redeem",
            json={
                "browser_ticket": client.cookies.get("remote_ops_guacamole_ticket"),
                "browser_session": client.cookies.get("remote_ops_browser_session"),
                "catalog_digest": CATALOG_DIGEST,
            },
            headers={
                "X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()
            },
        )

        assert extension_redeem.status_code == 200
        assert extension_redeem.json()["connection_id"] == "workspace-connection-sql-01"
    finally:
        store.engine.dispose()


def test_sql_store_extension_redeem_rejects_catalog_changed_after_handoff(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-catalog-mismatch.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-02",
        lease_id=uuid4(),
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    client = TestClient(
        create_app(service.settings, configured_service=service), base_url="https://testserver"
    )

    try:
        browser_redeem = client.post(
            "/v1/browser/redeem",
            json={"launch_reference": launch_reference, "redeem_attempt_id": str(uuid4())},
            headers={"Origin": "https://ops.test"},
            follow_redirects=False,
        )
        assert browser_redeem.status_code == 303
        assert client.get("/v1/browser/handoff", follow_redirects=False).status_code == 303

        extension_redeem = client.post(
            "/v1/extension/redeem",
            json={
                "browser_ticket": client.cookies.get("remote_ops_guacamole_ticket"),
                "browser_session": client.cookies.get("remote_ops_browser_session"),
                "catalog_digest": "b" * 64,
            },
            headers={
                "X-Guacamole-Extension-Key": service.settings.extension_key.get_secret_value()
            },
        )

        assert extension_redeem.status_code == 409
        assert extension_redeem.json() == {
            "error": {
                "code": "GUACAMOLE_CATALOG_BINDING_MISMATCH",
                "message": "Guacamole catalog binding failed",
                "details": None,
            }
        }
    finally:
        store.engine.dispose()


def test_sql_store_revoked_terminal_disconnect_without_predecessor_is_durable(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-revoked-disconnect.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-revoked",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=lease_id,
        reason="FORCE_RELEASED",
    )

    try:
        disconnect = service.extension_event(
            raw_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            event_type="disconnect",
            guacamole_session_id="sql-revoked-no-connect",
            disconnect_reason="server",
        )
        assert disconnect.predecessor_key is None
        with store.sessions() as session:
            row = session.scalar(select(EventRow).where(EventRow.event_key == disconnect.event_key))
        assert row is not None
        assert row.predecessor_key is None
    finally:
        store.engine.dispose()


def test_sql_disconnect_queued_before_revoke_reaches_worker_without_connect(tmp_path) -> None:
    """SQL workers must release a validated close after its launch is revoked."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-queued-revoke.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-queued-revoke",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="sql-queued-before-revoke",
        disconnect_reason="server",
    )
    assert disconnect.predecessor_key == pending_connect_key(
        lease_id, "sql-queued-before-revoke", ticket_digest=digest(redirect.ticket)
    )

    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=lease_id,
        reason="FORCE_RELEASED",
    )

    try:
        worker = EventWorker(service.settings, store, service.control)
        delivered = worker.run_once()

        assert delivered is not None
        assert delivered.event_type == "disconnect"
        persisted = store.find_event(disconnect.event_key)
        assert persisted is not None
        assert persisted.status == EventState.DELIVERED
        assert persisted.predecessor_key is None
    finally:
        store.engine.dispose()


def test_sql_disconnect_queued_before_ticket_revoke_reaches_worker_without_connect(
    tmp_path,
) -> None:
    """A ticket-only revoke is scoped to the matching launch and lease."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-ticket-revoke.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-ticket-revoke",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="sql-queued-before-ticket-revoke",
        disconnect_reason="server",
    )
    assert disconnect.predecessor_key == pending_connect_key(
        lease_id, "sql-queued-before-ticket-revoke", ticket_digest=digest(redirect.ticket)
    )

    store.revoke_ticket(digest(redirect.ticket))
    launch = store.get_launch(launch_reference)
    assert launch is not None and launch.state == LaunchState.ISSUED

    try:
        worker = EventWorker(service.settings, store, service.control)
        delivered = worker.run_once()

        assert delivered is not None
        assert delivered.event_type == "disconnect"
        persisted = store.find_event(disconnect.event_key)
        assert persisted is not None
        assert persisted.status == EventState.DELIVERED
        assert persisted.predecessor_key is None
    finally:
        store.engine.dispose()


def test_sql_ticket_revoke_does_not_cross_lease_for_predecessor_bypass(tmp_path) -> None:
    """A revoked ticket on the same launch but another lease cannot fence an event."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-cross-lease-ticket.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-cross-lease-ticket",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="sql-cross-lease-ticket",
        disconnect_reason="server",
    )

    unrelated_session_id = uuid4()
    with store.sessions() as session:
        session.add(
            BrowserSessionRow(
                id=unrelated_session_id,
                lease_id=uuid4(),
                launch_reference=launch_reference,
                session_digest="d" * 64,
                expires_at=datetime.now(timezone.utc).replace(tzinfo=None),
                active=0,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        session.add(
            BrowserTicketRow(
                ticket_digest="c" * 64,
                id=uuid4(),
                session_id=unrelated_session_id,
                launch_reference=launch_reference,
                attempt_id=uuid4(),
                operation=Operation.INITIAL_REDEEM.value,
                authorization_id=None,
                expires_at=datetime.now(timezone.utc).replace(tzinfo=None),
                state="REVOKED",
            )
        )
        session.commit()

    try:
        worker = EventWorker(service.settings, store, service.control)
        assert worker.run_once() is None
        persisted = store.find_event(disconnect.event_key)
        assert persisted is not None
        assert persisted.predecessor_key == pending_connect_key(
            lease_id, "sql-cross-lease-ticket", ticket_digest=digest(redirect.ticket)
        )
    finally:
        store.engine.dispose()


def test_sql_ticket_revoke_only_fences_the_exact_disconnect_ticket(tmp_path) -> None:
    """SQL ordering must not use another ticket from the same launch."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-ticket-identity.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-ticket-identity",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    first_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    second_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )

    store.revoke_ticket(digest(first_redirect.ticket))
    disconnect = service.extension_event(
        raw_ticket=second_redirect.ticket,
        browser_session=second_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="sql-ticket-identity-tunnel",
        disconnect_reason="server",
    )

    try:
        worker = EventWorker(service.settings, store, service.control)
        assert worker.run_once() is None
        persisted = store.find_event(disconnect.event_key)
        assert persisted is not None
        assert persisted.predecessor_key is not None

        store.revoke_ticket(digest(second_redirect.ticket))
        delivered = worker.run_once()
        assert delivered is not None
        assert delivered.event_id == disconnect.event_id
    finally:
        store.engine.dispose()


def test_sql_disconnect_idempotency_is_bound_to_launch_reference(tmp_path) -> None:
    """SQL exact replay is per launch even when lease and tunnel are reused."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-launch-identity.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    first_reference = f"remote-launch:{uuid4()}"
    second_reference = f"remote-launch:{uuid4()}"
    for reference in (first_reference, second_reference):
        service.issue_launch(
            connection_id="workspace-connection-sql-launch-identity",
            lease_id=lease_id,
            launch_reference=reference,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            catalog_digest=CATALOG_DIGEST,
        )
    first_redirect = service.redeem(
        launch_reference=first_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    second_redirect = service.redeem(
        launch_reference=second_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )

    try:
        first = service.extension_event(
            raw_ticket=first_redirect.ticket,
            browser_session=first_redirect.browser_session,
            event_type="disconnect",
            guacamole_session_id="sql-same-tunnel-different-launch",
            disconnect_reason="server",
        )
        replay = service.extension_event(
            raw_ticket=first_redirect.ticket,
            browser_session=first_redirect.browser_session,
            event_type="disconnect",
            guacamole_session_id="sql-same-tunnel-different-launch",
            disconnect_reason="server",
        )
        second = service.extension_event(
            raw_ticket=second_redirect.ticket,
            browser_session=second_redirect.browser_session,
            event_type="disconnect",
            guacamole_session_id="sql-same-tunnel-different-launch",
            disconnect_reason="server",
        )

        assert replay.event_id == first.event_id
        assert second.event_id != first.event_id
        assert second.launch_reference == second_reference
    finally:
        store.engine.dispose()


def test_sql_ticket_revoked_terminal_disconnect_fences_later_connect(tmp_path) -> None:
    """SQL must reject reopening a tunnel after a ticket-only close delivered."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-terminal-fence.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-terminal-fence",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    first_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    second_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )

    tunnel = "sql-terminal-fence-tunnel"
    disconnect = service.extension_event(
        raw_ticket=second_redirect.ticket,
        browser_session=second_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    assert disconnect.predecessor_key == pending_connect_key(
        lease_id, tunnel, ticket_digest=digest(second_redirect.ticket)
    )
    store.revoke_ticket(digest(second_redirect.ticket))

    try:
        worker = EventWorker(service.settings, store, service.control)
        delivered = worker.run_once()
        assert delivered is not None and delivered.event_id == disconnect.event_id
        # Keep a non-null historical predecessor on the terminal row.  A
        # delivered disconnect is still terminal even when its predecessor
        # was retained for audit/debugging; the connect fence must not depend
        # on the predecessor being cleared.
        with store.sessions() as session:
            row = session.scalar(select(EventRow).where(EventRow.event_key == disconnect.event_key))
            assert row is not None
            row.predecessor_key = "historical-connect-predecessor"
            session.commit()
        persisted = store.find_event(disconnect.event_key)
        assert (
            persisted is not None and persisted.predecessor_key == "historical-connect-predecessor"
        )

        with pytest.raises(GatewayError) as error:
            service.extension_event(
                raw_ticket=first_redirect.ticket,
                browser_session=first_redirect.browser_session,
                event_type="connect",
                guacamole_session_id=tunnel,
            )
        assert error.value.code == "GUACAMOLE_SESSION_CONFLICT"
        assert error.value.diagnostic_reason == "TERMINAL_DISCONNECT_ORDER"
    finally:
        store.engine.dispose()


def test_sql_disconnect_first_without_revoke_allows_later_connect_and_disconnect(tmp_path) -> None:
    """SQL must retain the ordinary delayed-connect ordering contract."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-delayed-connect.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-delayed-connect",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    tunnel = "sql|normal|delayed-connect"

    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    try:
        worker = EventWorker(service.settings, store, service.control)
        assert worker.run_once() is None

        connect = service.extension_event(
            raw_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            event_type="connect",
            guacamole_session_id=tunnel,
        )
        assert worker.run_once() is not None
        assert worker.run_once() is not None
        assert store.find_event(connect.event_key).status == EventState.DELIVERED  # type: ignore[union-attr]
        assert store.find_event(disconnect.event_key).status == EventState.DELIVERED  # type: ignore[union-attr]
    finally:
        store.engine.dispose()


def test_sql_legacy_pipe_marker_allows_delayed_connect(tmp_path) -> None:
    """Rows written with the pre-length legacy marker remain processable."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-legacy-pipe.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-legacy-pipe",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    tunnel = "legacy|pipe|sql-tunnel"
    disconnect = service.receive_disconnect(
        DisconnectEvent(
            lease_id=lease_id,
            guacamole_session_id=tunnel,
            disconnect_reason="server",
        )
    )
    with store.sessions() as session:
        row = session.scalar(select(EventRow).where(EventRow.event_key == disconnect.event_key))
        assert row is not None
        row.predecessor_key = f"connect-pending|{lease_id}|{tunnel}"
        session.commit()
    service.receive_connect(
        ConnectEvent(
            lease_id=lease_id,
            connection_id="conn-sql-legacy-pipe",
            launch_reference=launch_reference,
            guacamole_session_id=tunnel,
        )
    )

    try:
        worker = EventWorker(service.settings, store, service.control)
        assert worker.run_once() is not None
        assert worker.run_once() is not None
        persisted = store.find_event(disconnect.event_key)
        assert persisted is not None and persisted.status == EventState.DELIVERED
    finally:
        store.engine.dispose()


def test_sql_legacy_session_ticket_suffix_is_not_mistaken_for_ticket_binding(tmp_path) -> None:
    """A legacy session suffix cannot authorize an unrelated revoked ticket."""

    database_url = (
        f"sqlite+pysqlite:///{(tmp_path / 'gateway-legacy-ticket-suffix.db').as_posix()}"
    )
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-legacy-ticket-suffix",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    first_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    second_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )

    tunnel = f"legacy-session|ticket={digest(second_redirect.ticket)}"
    disconnect = service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    with store.sessions() as session:
        row = session.scalar(select(EventRow).where(EventRow.event_key == disconnect.event_key))
        assert row is not None
        row.predecessor_key = f"connect-pending|{lease_id}|{tunnel}"
        session.commit()
    store.revoke_ticket(digest(second_redirect.ticket))

    try:
        worker = EventWorker(service.settings, store, service.control)
        assert worker.run_once() is None
        persisted = store.find_event(disconnect.event_key)
        assert persisted is not None
        assert persisted.predecessor_key is not None
    finally:
        store.engine.dispose()


def test_sql_pending_connect_marker_bounds_utf8_session_length(tmp_path) -> None:
    """The persisted marker stays below the MySQL predecessor column limit."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-marker-length.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-marker-length",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session
    )
    tunnel = "中" * 255
    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )

    try:
        assert disconnect.predecessor_key is not None
        assert len(disconnect.predecessor_key.encode("utf-8")) < 768
        assert "中" not in disconnect.predecessor_key
        with store.sessions() as session:
            row = session.scalar(select(EventRow).where(EventRow.event_key == disconnect.event_key))
            assert row is not None
            assert row.predecessor_key == disconnect.predecessor_key
    finally:
        store.engine.dispose()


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


def test_extension_disconnect_idempotency_is_bound_to_launch_reference() -> None:
    """A reused tunnel id in another launch gets a distinct terminal fact."""

    service, store = make_extension_service()
    lease_id = uuid4()
    first_reference = f"remote-launch:{uuid4()}"
    second_reference = f"remote-launch:{uuid4()}"
    for reference in (first_reference, second_reference):
        service.issue_launch(
            connection_id="workspace-connection-launch-identity",
            lease_id=lease_id,
            launch_reference=reference,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            catalog_digest=CATALOG_DIGEST,
        )
    first_redirect = service.redeem(
        launch_reference=first_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    second_redirect = service.redeem(
        launch_reference=second_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )

    first = service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="same-tunnel-different-launch",
        disconnect_reason="server",
    )
    replay = service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="same-tunnel-different-launch",
        disconnect_reason="server",
    )
    second = service.extension_event(
        raw_ticket=second_redirect.ticket,
        browser_session=second_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="same-tunnel-different-launch",
        disconnect_reason="server",
    )

    assert replay.event_id == first.event_id
    assert second.event_id != first.event_id
    assert second.launch_reference == second_reference
    assert len(store.events) == 2


def test_extension_event_replay_after_release_returns_existing_event() -> None:
    service, _store, _control, lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    first = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="late-event-tunnel",
    )

    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=UUID(lease_id),
        reason="LEASE_RELEASED",
    )

    replay = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="late-event-tunnel",
    )
    assert replay.event_id == first.event_id


def test_old_ticket_new_event_is_rejected_after_revoke() -> None:
    """Exact event replay may be idempotent; a new old-ticket event stays 409."""

    service, _store, _control, lease_id, launch_reference = _issued_service()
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
        guacamole_session_id="old-ticket-tunnel",
    )
    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=UUID(lease_id),
        reason="LEASE_RELEASED",
    )

    with pytest.raises(GatewayError) as error:
        service.extension_event(
            raw_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            event_type="connect",
            guacamole_session_id="old-ticket-new-event",
        )

    assert getattr(error.value, "code", None) == "GUACAMOLE_SESSION_CONFLICT"
    assert getattr(error.value, "diagnostic_reason", None) == "REVOKED_EVENT_ORDER"


def test_revoked_tunnel_accepts_disconnect_after_durable_connect_event() -> None:
    service, _store, _control, lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    connect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="revoked-order-tunnel",
    )
    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=UUID(lease_id),
        reason="FORCE_RELEASED",
    )

    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="revoked-order-tunnel",
        disconnect_reason="server",
    )

    assert disconnect.predecessor_key == connect.event_key


def test_revoked_tunnel_accepts_terminal_disconnect_without_connect_predecessor() -> None:
    """A verified close must not wait forever for a lost connect outbox row."""

    service, store, _control, lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=UUID(lease_id),
        reason="FORCE_RELEASED",
    )

    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="revoked-no-connect-tunnel",
        disconnect_reason="server",
    )

    assert disconnect.event_type == "disconnect"
    assert disconnect.predecessor_key is None
    assert store.events[disconnect.event_key].status == EventState.READY


def test_memory_terminal_disconnect_with_predecessor_fences_later_connect() -> None:
    """Memory must retain the same terminal fence as the SQL store."""

    service, store, _control, lease_id, launch_reference = _issued_service()
    first_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    second_redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )

    tunnel = "memory-terminal-fence-tunnel"
    disconnect = service.extension_event(
        raw_ticket=second_redirect.ticket,
        browser_session=second_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    store.revoke_ticket(digest(second_redirect.ticket))
    worker = EventWorker(service.settings, store, _Control())
    delivered = worker.run_once()
    assert delivered is not None and delivered.event_id == disconnect.event_id
    persisted = store.find_event(disconnect.event_key)
    assert persisted is not None
    persisted.predecessor_key = "historical-connect-predecessor"

    with pytest.raises(GatewayError) as error:
        service.extension_event(
            raw_ticket=first_redirect.ticket,
            browser_session=first_redirect.browser_session,
            event_type="connect",
            guacamole_session_id=tunnel,
        )
    assert error.value.code == "GUACAMOLE_SESSION_CONFLICT"
    assert error.value.diagnostic_reason == "TERMINAL_DISCONNECT_ORDER"


def test_revoked_ticket_cannot_create_a_new_extension_event() -> None:
    service, _store, _control, lease_id, launch_reference = _issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=UUID(lease_id),
        reason="LEASE_RELEASED",
    )

    with pytest.raises(Exception) as caught:
        service.extension_event(
            raw_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            event_type="connect",
            guacamole_session_id="new-after-release",
        )
    assert getattr(caught.value, "code", None) == "GUACAMOLE_SESSION_CONFLICT"


def test_extension_event_rechecks_revocation_atomically_before_insert() -> None:
    store = _RevokingStore()
    service, _store = make_extension_service(store)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-race",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    with pytest.raises(Exception) as caught:
        service.extension_event(
            raw_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            event_type="connect",
            guacamole_session_id="race-after-release",
        )
    assert getattr(caught.value, "code", None) == "GUACAMOLE_SESSION_CONFLICT"
    assert not store.events


def test_extension_event_rechecks_browser_session_active_before_insert() -> None:
    store = _DeactivatingStore()
    service, _store = make_extension_service(store)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-session-race",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    with pytest.raises(GatewayError) as caught:
        service.extension_event(
            raw_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            event_type="connect",
            guacamole_session_id="race-after-session-deactivation",
        )
    assert caught.value.code == "GUACAMOLE_SESSION_CONFLICT"
    assert caught.value.diagnostic_reason == "BROWSER_SESSION_CONTEXT_MISMATCH"
    assert not store.events


def test_sql_extension_event_rechecks_browser_session_active_before_insert(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-session-race.db').as_posix()}"
    store = _DeactivatingSqlStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-sql-session-race",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    try:
        with pytest.raises(GatewayError) as caught:
            service.extension_event(
                raw_ticket=redirect.ticket,
                browser_session=redirect.browser_session,
                event_type="connect",
                guacamole_session_id="sql-race-after-session-deactivation",
            )
        assert caught.value.code == "GUACAMOLE_SESSION_CONFLICT"
        assert caught.value.diagnostic_reason == "BROWSER_SESSION_CONTEXT_MISMATCH"
        with store.sessions() as session:
            assert session.scalar(select(EventRow)) is None
    finally:
        store.engine.dispose()


def test_same_guacamole_session_cannot_cross_leases() -> None:
    service, store, _control, first_lease_text, first_reference = _issued_service()
    second_lease = uuid4()
    second_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="workspace-connection-02",
        lease_id=second_lease,
        launch_reference=second_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    first_redirect = service.redeem(
        launch_reference=first_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    second_redirect = service.redeem(
        launch_reference=second_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )
    session_id = "tunnel-cross-lease"
    service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="connect",
        guacamole_session_id=session_id,
    )
    with pytest.raises(Exception) as caught:
        service.extension_event(
            raw_ticket=second_redirect.ticket,
            browser_session=second_redirect.browser_session,
            event_type="connect",
            guacamole_session_id=session_id,
        )
    assert getattr(caught.value, "code", None) == "GUACAMOLE_SESSION_CONFLICT"
    assert len(store.events) == 1


def test_sql_store_extension_event_replay_revocation_and_cross_lease(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-extension.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    first_lease = uuid4()
    first_reference = f"remote-launch:{uuid4()}"
    second_lease = uuid4()
    second_reference = f"remote-launch:{uuid4()}"
    for lease_id, reference, connection_id in (
        (first_lease, first_reference, "sql-connection-01"),
        (second_lease, second_reference, "sql-connection-02"),
    ):
        service.issue_launch(
            connection_id=connection_id,
            lease_id=lease_id,
            launch_reference=reference,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            catalog_digest=CATALOG_DIGEST,
        )
    first_redirect = service.redeem(
        launch_reference=first_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    second_redirect = service.redeem(
        launch_reference=second_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )
    first = service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="connect",
        guacamole_session_id="sql-tunnel",
    )
    replay = service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="connect",
        guacamole_session_id="sql-tunnel",
    )
    assert replay.event_id == first.event_id
    with pytest.raises(Exception) as caught:
        service.extension_event(
            raw_ticket=second_redirect.ticket,
            browser_session=second_redirect.browser_session,
            event_type="connect",
            guacamole_session_id="sql-tunnel",
        )
    assert getattr(caught.value, "code", None) == "GUACAMOLE_SESSION_CONFLICT"
    service.revoke_launch(
        launch_reference=first_reference, lease_id=first_lease, reason="LEASE_RELEASED"
    )
    late = service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="connect",
        guacamole_session_id="sql-tunnel",
    )
    assert late.event_id == first.event_id
    store.engine.dispose()


def test_sql_store_accepts_second_lease_after_reconnect_and_release(tmp_path) -> None:
    """The legal two-lease sequence keeps fresh ticket/session/tunnel facts."""

    database_url = f"sqlite+pysqlite:///{(tmp_path / 'gateway-two-leases.db').as_posix()}"
    store = SqlAlchemyStore(database_url)
    store.initialize_schema()
    service, _store = make_extension_service(store, database_url=database_url)
    first_lease = uuid4()
    first_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="sql-connection-first",
        lease_id=first_lease,
        launch_reference=first_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    first_redirect = service.redeem(
        launch_reference=first_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=first_redirect.ticket, browser_cookie=first_redirect.browser_session
    )
    service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="connect",
        guacamole_session_id="sql-first-tunnel",
    )
    service.extension_event(
        raw_ticket=first_redirect.ticket,
        browser_session=first_redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id="sql-first-tunnel",
        disconnect_reason="client",
    )
    reconnect = service.reconnect(
        browser_cookie=first_redirect.browser_session,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=reconnect.ticket, browser_cookie=reconnect.browser_session)
    service.extension_event(
        raw_ticket=reconnect.ticket,
        browser_session=reconnect.browser_session,
        event_type="connect",
        guacamole_session_id="sql-first-reconnect-tunnel",
    )
    service.revoke_launch(
        launch_reference=first_reference,
        lease_id=first_lease,
        reason="LEASE_RELEASED",
    )
    service.extension_event(
        raw_ticket=reconnect.ticket,
        browser_session=reconnect.browser_session,
        event_type="disconnect",
        guacamole_session_id="sql-first-reconnect-tunnel",
        disconnect_reason="server",
    )

    second_lease = uuid4()
    second_reference = f"remote-launch:{uuid4()}"
    service.issue_launch(
        connection_id="sql-connection-second",
        lease_id=second_lease,
        launch_reference=second_reference,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    second_redirect = service.redeem(
        launch_reference=second_reference, attempt_id=uuid4(), origin="https://ops.test"
    )
    service.consume_ticket(
        raw_ticket=second_redirect.ticket, browser_cookie=second_redirect.browser_session
    )
    accepted = service.extension_event(
        raw_ticket=second_redirect.ticket,
        browser_session=second_redirect.browser_session,
        event_type="connect",
        guacamole_session_id="sql-second-tunnel",
    )
    assert accepted.event_type == "connect"
    assert accepted.lease_id == second_lease
    store.engine.dispose()


def test_browser_ticket_uses_cookie_only_fixed_handoff_for_the_extension() -> None:
    service, _store, _control, _lease_id, launch_reference = _issued_service()
    application = create_app(service.settings, configured_service=service)
    client = TestClient(application, base_url="https://testserver")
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
