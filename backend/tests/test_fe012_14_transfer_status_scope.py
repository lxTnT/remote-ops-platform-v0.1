from __future__ import annotations

import uuid
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any, cast

from fastapi import Response
from fastapi.testclient import TestClient
from httpx import Response as HttpxResponse
from pytest import MonkeyPatch
from sqlalchemy.orm import Session

from app.api import workspaces
from app.api.dependencies import get_db
from app.core.config import get_settings
from app.db.models import FileTransferSetting, WorkspaceLeaseStatus
from app.main import create_app
from app.workspaces.file_transfer import GLOBAL_SETTING_ID


class _SettingsSession:
    def __init__(self, setting: FileTransferSetting | None) -> None:
        self._setting = setting

    def get(self, model: type[object], object_id: Any) -> FileTransferSetting | None:
        assert model is FileTransferSetting
        assert object_id == GLOBAL_SETTING_ID
        return self._setting

    def add(self, value: object) -> None:
        del value

    def commit(self) -> None:
        return None


def _status_context(*, upload: bool, download: bool) -> SimpleNamespace:
    return SimpleNamespace(
        lease=SimpleNamespace(
            file_upload_enabled=upload,
            file_download_enabled=download,
            status=WorkspaceLeaseStatus.IN_USE,
        )
    )


def _call_status(
    monkeypatch: MonkeyPatch,
    context: SimpleNamespace,
    setting: FileTransferSetting,
) -> workspaces.GuacamoleTransferStatusResponse:
    def resolved_context(*args: object, **kwargs: object) -> SimpleNamespace:
        del args, kwargs
        return context

    monkeypatch.setattr(
        workspaces, "resolve_transfer_launch_context", resolved_context
    )
    payload = workspaces.GuacamoleTransferPolicyRequest(
        lease_id=uuid.uuid4(), launch_reference="remote-launch:test"
    )
    return workspaces.guacamole_transfer_status(
        payload, Response(), cast(Session, _SettingsSession(setting))
    )


def test_healthy_enabled_lease_status_is_global_recovery_proof(
    monkeypatch: MonkeyPatch,
) -> None:
    result = _call_status(
        monkeypatch,
        _status_context(upload=True, download=False),
        FileTransferSetting(id="global", kill_switch_enabled=False, state_version=7),
    )

    assert result.scope == "GLOBAL"
    assert result.kill_switch_enabled is False
    assert result.lease_transfer_allowed is True
    assert result.state_version == 7


def test_lease_only_disabled_status_remains_lease_scoped(monkeypatch: MonkeyPatch) -> None:
    result = _call_status(
        monkeypatch,
        _status_context(upload=False, download=False),
        FileTransferSetting(id="global", kill_switch_enabled=False, state_version=7),
    )

    assert result.scope == "LEASE"
    assert result.lease_transfer_allowed is False
    assert result.reason_code == "FILE_TRANSFER_NOT_ENABLED"


def test_global_kill_switch_status_remains_global_and_denied(
    monkeypatch: MonkeyPatch,
) -> None:
    result = _call_status(
        monkeypatch,
        _status_context(upload=True, download=True),
        FileTransferSetting(id="global", kill_switch_enabled=True, state_version=8),
    )

    assert result.scope == "GLOBAL"
    assert result.kill_switch_enabled is True
    assert result.lease_transfer_allowed is False
    assert result.reason_code == "GLOBAL_TRANSFER_DISABLED"


def _route_status(
    monkeypatch: MonkeyPatch,
    context: SimpleNamespace,
    setting: FileTransferSetting | None,
    *,
    payload: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> HttpxResponse:
    """Call the production ASGI route, including its control-key dependency."""

    monkeypatch.setenv("APP_GUACAMOLE_CONTROL_KEY", "fe012-route-control-key")
    get_settings.cache_clear()
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        yield cast(Session, _SettingsSession(setting))

    application.dependency_overrides[get_db] = override_db

    def resolved_context(*args: object, **kwargs: object) -> SimpleNamespace:
        del args, kwargs
        return context

    monkeypatch.setattr(workspaces, "resolve_transfer_launch_context", resolved_context)
    request_payload = payload if payload is not None else {
        "lease_id": str(uuid.uuid4()),
        "launch_reference": "remote-launch:route-test",
    }
    request_headers = headers if headers is not None else {
        "X-Guacamole-Control-Key": "fe012-route-control-key",
    }
    with TestClient(application) as client:
        response = client.post(
            "/api/v1/guacamole/transfer-status",
            json=request_payload,
            headers=request_headers,
        )
    get_settings.cache_clear()
    return response


def test_transfer_status_route_returns_global_health_over_real_http(
    monkeypatch: MonkeyPatch,
) -> None:
    response = _route_status(
        monkeypatch,
        _status_context(upload=True, download=False),
        FileTransferSetting(id="global", kill_switch_enabled=False, state_version=9),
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
    assert body["lease_transfer_allowed"] is True
    assert body["state_version"] == 9
    assert body["reason_code"] == "OK"


def test_transfer_status_route_keeps_lease_denial_scoped_over_real_http(
    monkeypatch: MonkeyPatch,
) -> None:
    response = _route_status(
        monkeypatch,
        _status_context(upload=False, download=False),
        FileTransferSetting(id="global", kill_switch_enabled=False, state_version=9),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "LEASE"
    assert body["lease_transfer_allowed"] is False
    assert body["reason_code"] == "FILE_TRANSFER_NOT_ENABLED"


def test_transfer_status_route_fails_closed_for_missing_global_setting(
    monkeypatch: MonkeyPatch,
) -> None:
    response = _route_status(
        monkeypatch,
        _status_context(upload=True, download=True),
        None,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "GLOBAL"
    assert body["kill_switch_enabled"] is True
    assert body["lease_transfer_allowed"] is False
    assert body["reason_code"] == "GLOBAL_TRANSFER_STATE_UNAVAILABLE"


def test_transfer_status_route_rejects_missing_control_key_and_bad_payload(
    monkeypatch: MonkeyPatch,
) -> None:
    context = _status_context(upload=True, download=True)
    setting = FileTransferSetting(id="global", kill_switch_enabled=False, state_version=9)
    unauthorized = _route_status(monkeypatch, context, setting, headers={})
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "GUACAMOLE_CONTROL_UNAUTHORIZED"

    invalid = _route_status(
        monkeypatch,
        context,
        setting,
        payload={"lease_id": str(uuid.uuid4())},
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
