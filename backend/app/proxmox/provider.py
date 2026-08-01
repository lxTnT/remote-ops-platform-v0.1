"""Read-only Proxmox VM status providers.

Only the status endpoint is represented here.  The business layer depends on
the provider protocol and never constructs Proxmox URLs or headers itself.
"""

from __future__ import annotations

import json
import logging
import math
import socket
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from http.client import HTTPResponse
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from app.core.config import Settings
from app.db.models import ProxmoxStatus

logger = logging.getLogger(__name__)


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
    def get_vm_status(self, node: str, vm_id: int) -> ProxmoxVmSnapshot:
        """Read the current VM status; this protocol has no mutation methods."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _safe_base_url(value: object) -> str:
    raw = str(value).strip()
    parsed = urlsplit(raw)
    if parsed.scheme.lower() != "https" or not parsed.netloc or parsed.query or parsed.fragment:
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
        self._ssl_context = ssl.create_default_context()

    def get_vm_status(self, node: str, vm_id: int) -> ProxmoxVmSnapshot:
        if not node or vm_id < 0:
            raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
        if self._settings.proxmox_api_base_url is None or self._settings.proxmox_api_token is None:
            raise ProxmoxProviderError(ProxmoxFailureReason.NOT_CONFIGURED)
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
        try:
            with self._opener(
                request,
                timeout=self._settings.proxmox_timeout_seconds,
                context=self._ssl_context,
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

    def get_vm_status(self, node: str, vm_id: int) -> ProxmoxVmSnapshot:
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
    "ProxmoxFailureReason",
    "ProxmoxProvider",
    "ProxmoxProviderError",
    "ProxmoxVmSnapshot",
]
