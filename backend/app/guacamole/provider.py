"""Narrow Guacamole provider contracts.

The business layer only asks an injected provider to launch one already
configured connection.  It deliberately has no generic URL/method proxy,
admin-console operation, credential storage, or hospital-asset operation.
"""

from __future__ import annotations

import json
import re
import socket
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from http.client import HTTPResponse
from pathlib import Path
from typing import Protocol, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
from uuid import UUID

from app.core.config import Settings


class GuacamoleFailureReason(str, Enum):
    NOT_CONFIGURED = "not_configured"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    MALFORMED_RESPONSE = "malformed_response"
    CONFLICT = "conflict"
    TLS_ERROR = "tls_error"


class GuacamoleRevokeReason(str, Enum):
    """Finite reason contract shared by the backend and Gateway revoke seam."""

    LEASE_RELEASED = "LEASE_RELEASED"
    LEASE_EXPIRED = "LEASE_EXPIRED"
    FORCE_RELEASED = "FORCE_RELEASED"
    USER_DISCONNECT = "USER_DISCONNECT"
    NEW_SESSION_AFTER_DISCONNECT = "NEW_SESSION_AFTER_DISCONNECT"


def _revoke_reason(value: str) -> GuacamoleRevokeReason:
    try:
        return GuacamoleRevokeReason(value)
    except (TypeError, ValueError) as exc:
        raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE) from exc


@dataclass(frozen=True)
class GuacamoleLaunch:
    """Normalized pending-entry result; no session ID/token is exposed."""

    launch_reference: str


class GuacamoleProviderError(Exception):
    """A stable, redacted external-provider failure."""

    def __init__(self, reason: GuacamoleFailureReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class GuacamoleProvider(Protocol):
    def launch(
        self,
        *,
        connection_id: str,
        lease_id: UUID,
        launch_reference: str,
        expires_at: datetime,
        catalog_digest: str | None = None,
        collaboration_tracking: bool = False,
    ) -> GuacamoleLaunch:
        """Create/replay a constrained, short-lived pending entry.

        ``launch_reference`` is the provider idempotency reference. A gateway
        must treat retries with the same reference as the same entry.
        """

    def revoke(
        self,
        *,
        lease_id: UUID,
        launch_reference: str,
        reason: str,
    ) -> None:
        """Revoke one previously issued launch reference."""


class UnavailableGuacamoleProvider:
    """Default provider until a controlled Guacamole gateway is configured."""

    def launch(
        self,
        *,
        connection_id: str,
        lease_id: UUID,
        launch_reference: str,
        expires_at: datetime,
        catalog_digest: str | None = None,
        collaboration_tracking: bool = False,
    ) -> GuacamoleLaunch:
        del connection_id, lease_id, launch_reference, expires_at, catalog_digest
        del collaboration_tracking
        raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE)

    def revoke(self, *, lease_id: UUID, launch_reference: str, reason: str) -> None:
        del lease_id, launch_reference, reason
        raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE)


class _NoRedirectHandler(HTTPRedirectHandler):
    """Prevent a gateway from redirecting the provider to another host."""

    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


def _open_without_redirect(
    request: Request, *, timeout: float, context: ssl.SSLContext
) -> HTTPResponse:
    opener = build_opener(
        _NoRedirectHandler(),
        HTTPSHandler(context=context),
    )
    return cast(HTTPResponse, opener.open(request, timeout=timeout))


def _safe_gateway_url(value: object) -> str:
    """Validate the one fixed endpoint used by the launch protocol."""

    raw = str(value).strip()
    parsed = urlsplit(raw)
    try:
        hostname = parsed.hostname
    except ValueError as exc:
        raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED) from exc
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") != "/v1/launches"
    ):
        raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED)
    return urlunsplit(("https", parsed.netloc, "/v1/launches", "", ""))


def _safe_gateway_revoke_url(value: object) -> str:
    raw = str(value).strip()
    parsed = urlsplit(raw)
    try:
        hostname = parsed.hostname
    except ValueError as exc:
        raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED) from exc
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") != "/v1/launches"
    ):
        raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED)
    return urlunsplit(("https", parsed.netloc, "/v1/launches/revoke", "", ""))


class HttpGuacamoleGatewayProvider:
    """Call the narrowly scoped internal Guacamole launch gateway.

    The gateway contract is deliberately not Guacamole's administration API:
    one fixed HTTPS POST endpoint accepts a launch reference and an already
    configured connection mapping, and returns that same reference.  No
    caller-controlled URL, method, credentials, or provider response crosses
    this boundary.
    """

    _max_response_bytes = 64 * 1024

    def __init__(
        self,
        settings: Settings,
        *,
        opener: Callable[..., HTTPResponse] | None = None,
    ) -> None:
        self._settings = settings
        self._opener = opener or _open_without_redirect
        self._ssl_context: ssl.SSLContext | None = None

    def _configured_ssl_context(self) -> ssl.SSLContext:
        if self._ssl_context is not None:
            return self._ssl_context
        configured_path = self._settings.guacamole_gateway_ca_cert_file
        try:
            if configured_path:
                ca_path = Path(configured_path)
                if not ca_path.is_file() or not ca_path.stat().st_mode & 0o444:
                    raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED)
                context = ssl.create_default_context(cafile=str(ca_path))
            else:
                context = ssl.create_default_context()
        except GuacamoleProviderError:
            raise
        except (OSError, ssl.SSLError) as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.TLS_ERROR) from exc
        context.verify_mode = ssl.CERT_REQUIRED
        context.check_hostname = True
        self._ssl_context = context
        return context

    @staticmethod
    def _expires_at(value: datetime) -> str:
        normalized = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
        return normalized.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    def launch(
        self,
        *,
        connection_id: str,
        lease_id: UUID,
        launch_reference: str,
        expires_at: datetime,
        catalog_digest: str | None = None,
        collaboration_tracking: bool = False,
    ) -> GuacamoleLaunch:
        if (
            not connection_id.strip()
            or len(connection_id) > 255
            or not launch_reference.strip()
            or len(launch_reference) > 255
            or (catalog_digest is not None and not re.fullmatch(r"[0-9a-f]{64}", catalog_digest))
            or (catalog_digest is not None and collaboration_tracking)
        ):
            raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)
        if collaboration_tracking and not (
            self._settings.collaboration_enabled
            and self._settings.browser_transport_mode == "https"
        ):
            raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED)
        gateway_url = self._settings.guacamole_gateway_url
        gateway_key = self._settings.guacamole_gateway_key
        if gateway_url is None or gateway_key is None:
            raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED)
        endpoint = _safe_gateway_url(gateway_url)
        context = self._configured_ssl_context()
        body: dict[str, str | bool] = {
            "connection_id": connection_id,
            "lease_id": str(lease_id),
            "launch_reference": launch_reference,
            "expires_at": self._expires_at(expires_at),
        }
        # Only the controlled P2-003E path carries a catalog witness.  Keep the
        # established non-acceptance launch contract byte-for-byte narrow
        # instead of adding an ambiguous JSON null field.
        if catalog_digest is not None:
            body["catalog_digest"] = catalog_digest
        if collaboration_tracking:
            body["collaboration_tracking"] = True
        request_body = json.dumps(body, separators=(",", ":")).encode("utf-8")
        request = Request(
            endpoint,
            data=request_body,
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-Remote-Ops-Gateway-Key": gateway_key.get_secret_value(),
            },
        )
        try:
            with self._opener(
                request,
                timeout=self._settings.guacamole_gateway_timeout_seconds,
                context=context,
            ) as response:
                payload_bytes = response.read(self._max_response_bytes + 1)
            if len(payload_bytes) > self._max_response_bytes:
                raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)
            payload = json.loads(payload_bytes.decode("utf-8"))
        except GuacamoleProviderError:
            raise
        except HTTPError as exc:
            reason = (
                GuacamoleFailureReason.CONFLICT
                if 400 <= exc.code < 500 and exc.code not in {408, 429}
                else GuacamoleFailureReason.UNAVAILABLE
            )
            raise GuacamoleProviderError(reason) from exc
        except TimeoutError as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.TIMEOUT) from exc
        except ssl.SSLError as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.TLS_ERROR) from exc
        except URLError as exc:
            reason = (
                GuacamoleFailureReason.TIMEOUT
                if isinstance(exc.reason, (TimeoutError, socket.timeout))
                else GuacamoleFailureReason.TLS_ERROR
                if isinstance(exc.reason, ssl.SSLError)
                else GuacamoleFailureReason.UNAVAILABLE
            )
            raise GuacamoleProviderError(reason) from exc
        except OSError as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE) from exc
        except (UnicodeError, ValueError) as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE) from exc
        except Exception as exc:
            # Keep the external boundary fail-closed even if an injected
            # transport implementation raises an unexpected exception.  The
            # exception text is deliberately not propagated to the caller.
            raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE) from exc

        if not isinstance(payload, Mapping) or set(payload) != {"launch_reference"}:
            raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)
        returned_reference = payload.get("launch_reference")
        if returned_reference != launch_reference:
            raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)
        return GuacamoleLaunch(launch_reference=launch_reference)

    def revoke(self, *, lease_id: UUID, launch_reference: str, reason: str) -> None:
        revoke_reason = _revoke_reason(reason)
        if not launch_reference.strip() or len(launch_reference) > 255:
            raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)
        gateway_url = self._settings.guacamole_gateway_url
        gateway_key = self._settings.guacamole_gateway_key
        if gateway_url is None or gateway_key is None:
            raise GuacamoleProviderError(GuacamoleFailureReason.NOT_CONFIGURED)
        endpoint = _safe_gateway_revoke_url(gateway_url)
        context = self._configured_ssl_context()
        request = Request(
            endpoint,
            data=json.dumps(
                {
                    "lease_id": str(lease_id),
                    "launch_reference": launch_reference,
                    "reason": revoke_reason.value,
                },
                separators=(",", ":"),
            ).encode("utf-8"),
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-Remote-Ops-Gateway-Key": gateway_key.get_secret_value(),
            },
        )
        try:
            with self._opener(
                request,
                timeout=self._settings.guacamole_gateway_timeout_seconds,
                context=context,
            ) as response:
                payload_bytes = response.read(self._max_response_bytes + 1)
            if len(payload_bytes) > self._max_response_bytes:
                raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)
            payload = json.loads(payload_bytes.decode("utf-8"))
        except GuacamoleProviderError:
            raise
        except HTTPError as exc:
            reason_value = (
                GuacamoleFailureReason.CONFLICT
                if 400 <= exc.code < 500 and exc.code not in {408, 429}
                else GuacamoleFailureReason.UNAVAILABLE
            )
            raise GuacamoleProviderError(reason_value) from exc
        except TimeoutError as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.TIMEOUT) from exc
        except ssl.SSLError as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.TLS_ERROR) from exc
        except URLError as exc:
            reason_value = (
                GuacamoleFailureReason.TIMEOUT
                if isinstance(exc.reason, (TimeoutError, socket.timeout))
                else GuacamoleFailureReason.TLS_ERROR
                if isinstance(exc.reason, ssl.SSLError)
                else GuacamoleFailureReason.UNAVAILABLE
            )
            raise GuacamoleProviderError(reason_value) from exc
        except OSError as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE) from exc
        except (UnicodeError, ValueError) as exc:
            raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE) from exc
        if (
            not isinstance(payload, Mapping)
            or set(payload) != {"launch_reference", "status"}
            or payload.get("launch_reference") != launch_reference
            or payload.get("status") != "REVOKED"
        ):
            raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)


class FakeGuacamoleProvider:
    """Deterministic provider for local tests with no external side effects."""

    def __init__(
        self,
        launches: Mapping[str, GuacamoleLaunch] | None = None,
        failures: Mapping[str, GuacamoleFailureReason] | None = None,
    ) -> None:
        self.launches = dict(launches or {})
        self.failures = dict(failures or {})
        self.calls: list[tuple[str, UUID, str, datetime, str | None]] = []
        self._sequence = 0

    def launch(
        self,
        *,
        connection_id: str,
        lease_id: UUID,
        launch_reference: str,
        expires_at: datetime,
        catalog_digest: str | None = None,
        collaboration_tracking: bool = False,
    ) -> GuacamoleLaunch:
        del collaboration_tracking
        self.calls.append((connection_id, lease_id, launch_reference, expires_at, catalog_digest))
        reason = self.failures.get(connection_id)
        if reason is not None:
            raise GuacamoleProviderError(reason)
        configured = self.launches.get(connection_id)
        if configured is not None:
            return configured
        self._sequence += 1
        return GuacamoleLaunch(launch_reference=launch_reference)

    def revoke(self, *, lease_id: UUID, launch_reference: str, reason: str) -> None:
        del lease_id
        _revoke_reason(reason)
        if launch_reference in self.failures:
            raise GuacamoleProviderError(self.failures[launch_reference])


__all__ = [
    "FakeGuacamoleProvider",
    "GuacamoleFailureReason",
    "GuacamoleRevokeReason",
    "GuacamoleLaunch",
    "GuacamoleProvider",
    "GuacamoleProviderError",
    "HttpGuacamoleGatewayProvider",
    "UnavailableGuacamoleProvider",
]
