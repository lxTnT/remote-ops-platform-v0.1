"""Read-only Proxmox VM status providers.

Only the status endpoint is represented here.  The business layer depends on
the provider protocol and never constructs Proxmox URLs or headers itself.
"""

from __future__ import annotations

import json
import logging
import math
import os
import socket
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from http.client import HTTPResponse
from pathlib import Path
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from app.core.config import Settings
from app.db.models import ProxmoxStatus

logger = logging.getLogger(__name__)
PROXMOX_CALL_TIMEOUT_MAX_SECONDS = 10.0


class ProxmoxFailureReason(str, Enum):
    NOT_CONFIGURED = "not_configured"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    TIMEOUT = "timeout"
    TLS_ERROR = "tls_error"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    MALFORMED_RESPONSE = "malformed_response"


@dataclass(frozen=True)
class ProxmoxVmSnapshot:
    """Normalized, non-sensitive fields returned by a status read."""

    node: str
    vm_id: int
    name: str
    status: ProxmoxStatus
    uptime_seconds: int | None
    cpu_usage: float | None
    memory_used_bytes: int | None
    memory_max_bytes: int | None
    collected_at: datetime


class ProxmoxProviderError(Exception):
    """An external read failure with a stable, non-sensitive reason."""

    def __init__(self, reason: ProxmoxFailureReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class ProxmoxProvider(Protocol):
    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        """Read the current VM status; this protocol has no mutation methods."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _safe_base_url(value: object) -> str:
    raw = str(value).strip()
    parsed = urlsplit(raw)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.netloc
        or parsed.path.rstrip("/") != "/api2/json"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or "?" in raw
        or "#" in raw
    ):
        raise ProxmoxProviderError(ProxmoxFailureReason.NOT_CONFIGURED)
    return raw.rstrip("/")


def _status(value: object) -> ProxmoxStatus:
    if not isinstance(value, str):
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    normalized = value.strip().upper()
    return {
        "RUNNING": ProxmoxStatus.RUNNING,
        "STOPPED": ProxmoxStatus.STOPPED,
        "PAUSED": ProxmoxStatus.PAUSED,
    }.get(normalized, ProxmoxStatus.UNKNOWN)


def _optional_int(value: object, *, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    if isinstance(value, float) and not value.is_integer():
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    integer = int(value)
    if integer < 0:
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    del field
    return integer


def _optional_float(value: object, *, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    number = float(value)
    if number < 0 or not math.isfinite(number):
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    del field
    return number


class HttpProxmoxProvider:
    """Proxmox API client that performs only authenticated HTTPS GET reads."""

    def __init__(
        self,
        settings: Settings,
        *,
        opener: Callable[..., HTTPResponse] | None = None,
    ) -> None:
        self._settings = settings
        self._opener = opener or urlopen
        self._ssl_context: ssl.SSLContext | None = None

    def _configured_ssl_context(self) -> ssl.SSLContext:
        """Build the verified TLS context from the controlled CA file.

        The PVE CA is deliberately supplied as a runtime file, not as an
        environment variable or image asset.  Missing, unreadable, or invalid
        files fail closed; there is no fallback to the process default bundle
        or to an unverified context.
        """

        if self._ssl_context is not None:
            return self._ssl_context

        configured_path = self._settings.proxmox_ca_cert_file
        if not configured_path:
            raise ProxmoxProviderError(ProxmoxFailureReason.NOT_CONFIGURED)

        ca_path = Path(configured_path)
        try:
            if not ca_path.is_file() or not os.access(ca_path, os.R_OK):
                raise ProxmoxProviderError(ProxmoxFailureReason.NOT_CONFIGURED)
            context = ssl.create_default_context(cafile=os.fspath(ca_path))
        except ProxmoxProviderError:
            raise
        except ssl.SSLError as exc:
            raise ProxmoxProviderError(ProxmoxFailureReason.TLS_ERROR) from exc
        except OSError as exc:
            raise ProxmoxProviderError(ProxmoxFailureReason.NOT_CONFIGURED) from exc

        # Keep these invariants explicit even if the SSL library defaults ever
        # change.  A PVE CA must never become a reason to disable verification.
        context.verify_mode = ssl.CERT_REQUIRED
        context.check_hostname = True
        self._ssl_context = context
        return context

    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        if not node or vm_id < 0:
            raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
        if self._settings.proxmox_api_base_url is None or self._settings.proxmox_api_token is None:
            raise ProxmoxProviderError(ProxmoxFailureReason.NOT_CONFIGURED)
        ssl_context = self._configured_ssl_context()
        base = _safe_base_url(self._settings.proxmox_api_base_url)
        path = (
            f"{urlsplit(base).path.rstrip('/')}/nodes/{quote(node, safe='')}/"
            f"qemu/{vm_id}/status/current"
        )
        parsed = urlsplit(base)
        endpoint = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
        request = Request(
            endpoint,
            method="GET",
            headers={
                "Accept": "application/json",
                "Authorization": (
                    f"PVEAPIToken={self._settings.proxmox_api_token.get_secret_value()}"
                ),
            },
        )
        timeout = min(
            self._settings.proxmox_timeout_seconds,
            PROXMOX_CALL_TIMEOUT_MAX_SECONDS,
        )
        if timeout_seconds is not None:
            timeout = min(timeout, float(timeout_seconds))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ProxmoxProviderError(ProxmoxFailureReason.TIMEOUT)
        try:
            with self._opener(
                request,
                timeout=timeout,
                context=ssl_context,
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code == 401:
                reason = ProxmoxFailureReason.UNAUTHORIZED
            elif exc.code == 403:
                reason = ProxmoxFailureReason.FORBIDDEN
            elif exc.code == 404:
                reason = ProxmoxFailureReason.NOT_FOUND
            else:
                reason = ProxmoxFailureReason.PROVIDER_UNAVAILABLE
            raise ProxmoxProviderError(reason) from exc
        except TimeoutError as exc:
            raise ProxmoxProviderError(ProxmoxFailureReason.TIMEOUT) from exc
        except ssl.SSLError as exc:
            raise ProxmoxProviderError(ProxmoxFailureReason.TLS_ERROR) from exc
        except URLError as exc:
            reason = (
                ProxmoxFailureReason.TIMEOUT
                if isinstance(exc.reason, (TimeoutError, socket.timeout))
                else (
                    ProxmoxFailureReason.TLS_ERROR
                    if isinstance(exc.reason, ssl.SSLError)
                    or "CERTIFICATE" in str(exc.reason).upper()
                    else ProxmoxFailureReason.PROVIDER_UNAVAILABLE
                )
            )
            raise ProxmoxProviderError(reason) from exc
        except (OSError, TypeError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE) from exc

        return self._normalize(node=node, vm_id=vm_id, payload=payload)

    @staticmethod
    def _normalize(*, node: str, vm_id: int, payload: object) -> ProxmoxVmSnapshot:
        if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), Mapping):
            raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
        data = payload["data"]
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
        return ProxmoxVmSnapshot(
            node=node,
            vm_id=vm_id,
            name=name.strip(),
            status=_status(data.get("status")),
            uptime_seconds=_optional_int(data.get("uptime"), field="uptime"),
            cpu_usage=_optional_float(data.get("cpu"), field="cpu"),
            memory_used_bytes=_optional_int(data.get("mem"), field="mem"),
            memory_max_bytes=_optional_int(data.get("maxmem"), field="maxmem"),
            collected_at=_utcnow(),
        )


class FakeProxmoxProvider:
    """Deterministic provider for local tests; it has no external side effects."""

    def __init__(
        self,
        snapshots: Mapping[tuple[str, int], ProxmoxVmSnapshot] | None = None,
        failures: Mapping[tuple[str, int], ProxmoxFailureReason] | None = None,
    ) -> None:
        self.snapshots = dict(snapshots or {})
        self.failures = dict(failures or {})
        self.calls: list[tuple[str, int]] = []

    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        del timeout_seconds
        self.calls.append((node, vm_id))
        key = (node, vm_id)
        if key in self.failures:
            raise ProxmoxProviderError(self.failures[key])
        snapshot = self.snapshots.get(key)
        if snapshot is None:
            raise ProxmoxProviderError(ProxmoxFailureReason.NOT_FOUND)
        return snapshot


__all__ = [
    "FakeProxmoxProvider",
    "HttpProxmoxProvider",
    "PROXMOX_CALL_TIMEOUT_MAX_SECONDS",
    "ProxmoxFailureReason",
    "ProxmoxProvider",
    "ProxmoxProviderError",
    "ProxmoxVmSnapshot",
]
