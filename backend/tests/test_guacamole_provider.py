from __future__ import annotations

import json
import ssl
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.guacamole.provider import (
    GuacamoleFailureReason,
    GuacamoleProviderError,
    GuacamoleRevokeReason,
    HttpGuacamoleGatewayProvider,
)


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        return self.body if size < 0 else self.body[:size]


def _settings(tmp_path: Path, *, url: str = "https://gateway.invalid/v1/launches") -> Settings:
    return Settings(
        database_url=SecretStr("sqlite:///ignored"),
        guacamole_gateway_url=url,
        guacamole_gateway_key=SecretStr("synthetic-gateway-key"),
        guacamole_gateway_timeout_seconds=7.0,
    )


def test_http_gateway_provider_sends_only_fixed_post_contract(tmp_path: Path) -> None:
    calls: list[object] = []
    lease_id = uuid.uuid4()
    expires_at = datetime(2026, 8, 2, 1, 2, 3)

    def opener(request, *, timeout, context):  # type: ignore[no-untyped-def]
        calls.append((request, timeout, context))
        return _Response(json.dumps({"launch_reference": "remote-launch:one"}).encode())

    provider = HttpGuacamoleGatewayProvider(_settings(tmp_path), opener=opener)
    result = provider.launch(
        connection_id="synthetic-connection",
        lease_id=lease_id,
        launch_reference="remote-launch:one",
        expires_at=expires_at,
    )

    request, timeout, context = calls[0]
    assert result.launch_reference == "remote-launch:one"
    assert request.full_url == "https://gateway.invalid/v1/launches"
    assert request.get_method() == "POST"
    assert request.get_header("X-remote-ops-gateway-key") == "synthetic-gateway-key"
    assert request.get_header("Authorization") is None
    assert timeout == 7.0
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert json.loads(request.data) == {
        "connection_id": "synthetic-connection",
        "lease_id": str(lease_id),
        "launch_reference": "remote-launch:one",
        "expires_at": "2026-08-02T01:02:03Z",
    }


def test_http_gateway_provider_sends_tracking_only_on_explicit_opt_in(tmp_path: Path) -> None:
    settings = _settings(tmp_path).model_copy(
        update={"browser_transport_mode": "https", "collaboration_enabled": True},
    )
    captured: list[dict[str, object]] = []

    def opener(request, **_kwargs):  # type: ignore[no-untyped-def]
        captured.append(json.loads(request.data))
        return _Response(b'{"launch_reference":"remote-launch:tracking"}')

    provider = HttpGuacamoleGatewayProvider(settings, opener=opener)
    provider.launch(
        connection_id="synthetic-connection",
        lease_id=uuid.uuid4(),
        launch_reference="remote-launch:tracking",
        expires_at=datetime(2026, 8, 2, 1, 2, 3),
        collaboration_tracking=True,
    )
    assert captured[0]["collaboration_tracking"] is True

    settings.collaboration_enabled = False
    with pytest.raises(GuacamoleProviderError) as error:
        provider.launch(
            connection_id="synthetic-connection",
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:tracking",
            expires_at=datetime(2026, 8, 2, 1, 2, 3),
            collaboration_tracking=True,
        )
    assert error.value.reason == GuacamoleFailureReason.NOT_CONFIGURED
    assert len(captured) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://gateway.invalid/v1/launches",
        "https://gateway.invalid/other",
        "https://gateway.invalid/v1/launches?token=secret",
        "https://user:password@gateway.invalid/v1/launches",
    ],
)
def test_http_gateway_provider_rejects_non_fixed_endpoint_before_network(
    tmp_path: Path, url: str
) -> None:
    provider = HttpGuacamoleGatewayProvider(
        _settings(tmp_path, url=url),
        opener=lambda **_: (_ for _ in ()).throw(AssertionError("network must not be called")),
    )
    with pytest.raises(GuacamoleProviderError) as error:
        provider.launch(
            connection_id="synthetic-connection",
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            expires_at=datetime.now(timezone.utc),
        )
    assert error.value.reason == GuacamoleFailureReason.NOT_CONFIGURED


def test_http_gateway_provider_requires_key_and_keeps_unconfigured_fail_closed(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    settings.guacamole_gateway_key = None
    provider = HttpGuacamoleGatewayProvider(
        settings,
        opener=lambda **_: (_ for _ in ()).throw(AssertionError("network must not be called")),
    )
    with pytest.raises(GuacamoleProviderError) as error:
        provider.launch(
            connection_id="synthetic-connection",
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            expires_at=datetime.now(timezone.utc),
        )
    assert error.value.reason == GuacamoleFailureReason.NOT_CONFIGURED


def test_http_gateway_provider_fails_closed_for_missing_custom_ca(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.guacamole_gateway_ca_cert_file = str(tmp_path / "missing-ca.pem")
    provider = HttpGuacamoleGatewayProvider(
        settings,
        opener=lambda **_: (_ for _ in ()).throw(AssertionError("network must not be called")),
    )
    with pytest.raises(GuacamoleProviderError) as error:
        provider.launch(
            connection_id="synthetic-connection",
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            expires_at=datetime.now(timezone.utc),
        )
    assert error.value.reason == GuacamoleFailureReason.NOT_CONFIGURED


def test_http_gateway_provider_uses_configured_custom_ca(tmp_path: Path, monkeypatch) -> None:
    ca_file = tmp_path / "gateway-ca.pem"
    ca_file.write_text("synthetic-ca-bundle", encoding="ascii")
    settings = _settings(tmp_path)
    settings.guacamole_gateway_ca_cert_file = str(ca_file)
    configured_cafiles: list[str | None] = []

    from app.guacamole import provider as provider_module

    original_create_context = provider_module.ssl.create_default_context

    def recording_create_context(*args, **kwargs):  # type: ignore[no-untyped-def]
        configured_cafiles.append(kwargs.get("cafile"))
        return original_create_context()

    monkeypatch.setattr(provider_module.ssl, "create_default_context", recording_create_context)
    provider = HttpGuacamoleGatewayProvider(
        settings,
        opener=lambda *args, **kwargs: _Response(b'{"launch_reference":"remote-launch:one"}'),
    )
    provider.launch(
        connection_id="synthetic-connection",
        lease_id=uuid.uuid4(),
        launch_reference="remote-launch:one",
        expires_at=datetime.now(timezone.utc),
    )
    assert configured_cafiles == [str(ca_file)]


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b'{"launch_reference":"other"}',
        b'{"launch_reference":"remote-launch:one","token":"secret"}',
        b"not-json",
    ],
)
def test_http_gateway_provider_rejects_malformed_or_sensitive_response(
    tmp_path: Path, body: bytes
) -> None:
    provider = HttpGuacamoleGatewayProvider(
        _settings(tmp_path),
        opener=lambda *args, **kwargs: _Response(body),
    )
    with pytest.raises(GuacamoleProviderError) as error:
        provider.launch(
            connection_id="synthetic-connection",
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            expires_at=datetime.now(timezone.utc),
        )
    assert error.value.reason == GuacamoleFailureReason.MALFORMED_RESPONSE
    assert "secret" not in str(error.value)


def test_http_gateway_provider_maps_http_failures_without_leaking_response(tmp_path: Path) -> None:
    from urllib.error import HTTPError

    def opener(*args, **kwargs):
        raise HTTPError(
            "https://gateway.invalid/v1/launches",
            409,
            "synthetic conflict body",
            hdrs=None,
            fp=None,
        )

    provider = HttpGuacamoleGatewayProvider(_settings(tmp_path), opener=opener)
    with pytest.raises(GuacamoleProviderError) as error:
        provider.launch(
            connection_id="synthetic-connection",
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            expires_at=datetime.now(timezone.utc),
        )
    assert error.value.reason == GuacamoleFailureReason.CONFLICT
    assert "synthetic" not in str(error.value)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409])
def test_revoke_http_client_errors_are_permanent(tmp_path: Path, status: int) -> None:
    from urllib.error import HTTPError

    def opener(*args, **kwargs):
        raise HTTPError(
            "https://gateway.invalid/v1/launches/revoke",
            status,
            "synthetic response",
            hdrs=None,
            fp=None,
        )

    provider = HttpGuacamoleGatewayProvider(_settings(tmp_path), opener=opener)
    with pytest.raises(GuacamoleProviderError) as error:
        provider.revoke(
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            reason="LEASE_RELEASED",
        )
    assert error.value.reason == GuacamoleFailureReason.CONFLICT


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_revoke_rate_limit_and_server_errors_are_retryable(tmp_path: Path, status: int) -> None:
    from urllib.error import HTTPError

    def opener(*args, **kwargs):
        raise HTTPError(
            "https://gateway.invalid/v1/launches/revoke",
            status,
            "synthetic response",
            hdrs=None,
            fp=None,
        )

    provider = HttpGuacamoleGatewayProvider(_settings(tmp_path), opener=opener)
    with pytest.raises(GuacamoleProviderError) as error:
        provider.revoke(
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            reason="LEASE_RELEASED",
        )
    assert error.value.reason == GuacamoleFailureReason.UNAVAILABLE


def test_revoke_oserror_is_retryable_transport_failure(tmp_path: Path) -> None:
    provider = HttpGuacamoleGatewayProvider(
        _settings(tmp_path),
        opener=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("synthetic reset")),
    )
    with pytest.raises(GuacamoleProviderError) as error:
        provider.revoke(
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            reason="LEASE_RELEASED",
        )
    assert error.value.reason == GuacamoleFailureReason.UNAVAILABLE


def test_revoke_reason_contract_includes_housekeeping_and_rejects_unknown(tmp_path: Path) -> None:
    calls: list[object] = []

    def opener(request, *, timeout, context):  # type: ignore[no-untyped-def]
        del timeout, context
        calls.append(json.loads(request.data))
        return _Response(b'{"launch_reference":"remote-launch:one","status":"REVOKED"}')

    provider = HttpGuacamoleGatewayProvider(_settings(tmp_path), opener=opener)
    provider.revoke(
        lease_id=uuid.uuid4(),
        launch_reference="remote-launch:one",
        reason=GuacamoleRevokeReason.NEW_SESSION_AFTER_DISCONNECT.value,
    )
    assert calls[0]["reason"] == "NEW_SESSION_AFTER_DISCONNECT"

    with pytest.raises(GuacamoleProviderError) as error:
        provider.revoke(
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            reason="UNSAFE_REASON",
        )
    assert error.value.reason == GuacamoleFailureReason.MALFORMED_RESPONSE


def test_backend_revoke_reason_enum_matches_versioned_contract_fixture() -> None:
    fixture = json.loads(
        (Path(__file__).parents[2] / "gateway" / "contracts" / "revoke-reasons.json").read_text(
            encoding="utf-8"
        )
    )

    assert fixture["contract"] == "remote-ops-guacamole-revoke-reason"
    assert fixture["version"] == "v1"
    assert fixture["reasons"] == [reason.value for reason in GuacamoleRevokeReason]
    assert len(fixture["reasons"]) == len(set(fixture["reasons"]))


def test_http_gateway_provider_maps_unexpected_transport_errors_to_unavailable(
    tmp_path: Path,
) -> None:
    provider = HttpGuacamoleGatewayProvider(
        _settings(tmp_path),
        opener=lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("secret transport detail")
        ),
    )
    with pytest.raises(GuacamoleProviderError) as error:
        provider.launch(
            connection_id="synthetic-connection",
            lease_id=uuid.uuid4(),
            launch_reference="remote-launch:one",
            expires_at=datetime.now(timezone.utc),
        )
    assert error.value.reason == GuacamoleFailureReason.UNAVAILABLE
    assert "secret" not in str(error.value)


def test_provider_factory_is_configured_only_when_both_gateway_values_exist(monkeypatch) -> None:
    from app.api import workspaces as workspaces_api
    from app.guacamole import UnavailableGuacamoleProvider

    unconfigured = Settings(database_url=SecretStr("sqlite:///ignored"))
    monkeypatch.setattr("app.core.config.get_settings", lambda: unconfigured)
    assert isinstance(workspaces_api.get_guacamole_provider(), UnavailableGuacamoleProvider)

    configured = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        guacamole_gateway_url="https://gateway.invalid/v1/launches",
        guacamole_gateway_key=SecretStr("synthetic-gateway-key"),
        guacamole_control_key=SecretStr("synthetic-control-key"),
        guacamole_event_key=SecretStr("synthetic-event-key"),
    )
    monkeypatch.setattr("app.core.config.get_settings", lambda: configured)
    assert isinstance(workspaces_api.get_guacamole_provider(), HttpGuacamoleGatewayProvider)
