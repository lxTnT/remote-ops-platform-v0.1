from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterable
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.db.models import ResourceOnboardingOperation, WorkspacePool
from app.onboarding_contract import MAX_REQUEST_BYTES


def _asgi_scope(*, path: str, cookie: str, content_length: int | None) -> dict[str, Any]:
    headers = [
        (b"host", b"testserver"),
        (b"origin", b"http://localhost:5173"),
        (b"content-type", b"application/json"),
        (b"cookie", f"platform_session={cookie}".encode("ascii")),
    ]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode("ascii")))
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
        "state": {},
    }


async def _call_asgi(app: Any, scope: dict[str, Any], chunks: Iterable[bytes]) -> tuple[int, bytes]:
    chunk_list = list(chunks)
    messages = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunk_list) - 1}
        for index, chunk in enumerate(chunk_list)
    ]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        if messages:
            return messages.pop(0)
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    start = next(item for item in sent if item["type"] == "http.response.start")
    body = b"".join(item.get("body", b"") for item in sent if item["type"] == "http.response.body")
    return int(start["status"]), body


def _call(app: Any, scope: dict[str, Any], chunks: list[bytes]) -> tuple[int, bytes]:
    return asyncio.run(_call_asgi(app, scope, chunks))


def _oversized_body() -> bytes:
    payload = {"operation_key": str(uuid.uuid4()), "padding": "x" * (MAX_REQUEST_BYTES + 1024)}
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _configure_onboarding(local_context, monkeypatch):
    client, session, _admin = local_context
    login = client.post(
        "/api/v1/auth/local/login",
        json={"username": "admin", "password": "Admin-Password-123!"},
    )
    assert login.status_code == 200
    settings = Settings(
        database_url=SecretStr("sqlite://"),
        resource_onboarding_enabled=True,
        resource_onboarding_socket_path="/run/fe013d/body-limit.sock",
    )
    client.app.dependency_overrides[get_settings] = lambda: settings
    calls: list[tuple[uuid.UUID, dict[str, Any]]] = []

    class CountingRpc:
        enabled = True

        def submit(self, operation_id: uuid.UUID, credentials: dict[str, Any]) -> dict[str, Any]:
            calls.append((operation_id, credentials))
            return {
                "operation_id": str(operation_id),
                "status": "QUEUED",
                "stage": "ACCEPTED",
                "reason_code": "NONE",
                "sequence": 1,
                "credentials_received": True,
            }

    rpc = CountingRpc()
    monkeypatch.setattr("app.api.resource_onboarding.OnboardingRpcClient", lambda _settings: rpc)
    cookie = client.cookies.get("platform_session")
    assert cookie
    return client.app, session, cookie, calls


@pytest.mark.parametrize("declared_length", [None, 1])
def test_actual_asgi_body_limit_rejects_chunked_and_lying_content_length(
    local_context, monkeypatch, declared_length
):
    application, session, cookie, calls = _configure_onboarding(local_context, monkeypatch)
    body = _oversized_body()
    before = session.query(ResourceOnboardingOperation).count()
    chunks = [body[:9000], body[9000:18000], body[18000:]]
    status, raw = _call(
        application,
        _asgi_scope(
            path="/api/v1/admin/resource-onboarding/operations",
            cookie=cookie,
            content_length=declared_length,
        ),
        chunks,
    )
    assert status == 413
    assert json.loads(raw)["error"]["code"] == "REQUEST_TOO_LARGE"
    session.expire_all()
    assert session.query(ResourceOnboardingOperation).count() == before == 0
    assert calls == []


def test_actual_asgi_body_limit_accepts_exact_32k_boundary_and_preserves_auth_csrf(
    local_context, monkeypatch
):
    application, session, cookie, calls = _configure_onboarding(local_context, monkeypatch)
    pool = WorkspacePool(
        id=uuid.uuid4(),
        name="Synthetic body-limit pool",
        compatibility_key="rdp-default",
        enabled=True,
    )
    session.add(pool)
    session.commit()
    payload = {
        "operation_key": str(uuid.uuid4()),
        "mode": "CREATE",
        "proxmox_node": "synthetic-node",
        "proxmox_vm_id": 1234,
        "pve_selection_marker": "a" * 64,
        "pool_id": str(pool.id),
        "dedicated_environment_id": None,
        "compatibility_key": "rdp-default",
        "instance_id": None,
        "retry_of": None,
        "credentials": {
            "hostname": "synthetic.invalid",
            "port": 3389,
            "username": "synthetic-user",
            "password": "synthetic-password",
            "domain": None,
        },
    }
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < MAX_REQUEST_BYTES
    body = encoded + b" " * (MAX_REQUEST_BYTES - len(encoded))
    status, raw = _call(
        application,
        _asgi_scope(
            path="/api/v1/admin/resource-onboarding/operations",
            cookie=cookie,
            content_length=MAX_REQUEST_BYTES,
        ),
        [body[:8192], body[8192:16384], body[16384:24576], body[24576:]],
    )
    assert status == 202
    response = json.loads(raw)
    assert response["status"] == "QUEUED"
    assert len(calls) == 1
    session.expire_all()
    assert session.query(ResourceOnboardingOperation).count() == 1
