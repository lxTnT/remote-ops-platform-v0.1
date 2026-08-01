"""Narrow Guacamole provider contracts.

The business layer only asks an injected provider to launch one already
configured connection.  It deliberately has no generic URL/method proxy,
admin-console operation, credential storage, or hospital-asset operation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Protocol
from uuid import UUID


class GuacamoleFailureReason(str, Enum):
    NOT_CONFIGURED = "not_configured"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    MALFORMED_RESPONSE = "malformed_response"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class GuacamoleLaunch:
    """Normalized launch result; no Guacamole token or password is exposed."""

    guacamole_session_id: str


class GuacamoleProviderError(Exception):
    """A stable, redacted external-provider failure."""

    def __init__(self, reason: GuacamoleFailureReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class GuacamoleProvider(Protocol):
    def launch(
        self, *, connection_id: str, lease_id: UUID, expires_at: datetime
    ) -> GuacamoleLaunch:
        """Create a constrained, short-lived entry for an existing connection."""


class UnavailableGuacamoleProvider:
    """Default provider until a controlled Guacamole gateway is configured."""

    def launch(
        self, *, connection_id: str, lease_id: UUID, expires_at: datetime
    ) -> GuacamoleLaunch:
        del connection_id, lease_id, expires_at
        raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE)


class FakeGuacamoleProvider:
    """Deterministic provider for local tests with no external side effects."""

    def __init__(
        self,
        launches: Mapping[str, GuacamoleLaunch] | None = None,
        failures: Mapping[str, GuacamoleFailureReason] | None = None,
    ) -> None:
        self.launches = dict(launches or {})
        self.failures = dict(failures or {})
        self.calls: list[tuple[str, UUID, datetime]] = []
        self._sequence = 0

    def launch(
        self, *, connection_id: str, lease_id: UUID, expires_at: datetime
    ) -> GuacamoleLaunch:
        self.calls.append((connection_id, lease_id, expires_at))
        reason = self.failures.get(connection_id)
        if reason is not None:
            raise GuacamoleProviderError(reason)
        configured = self.launches.get(connection_id)
        if configured is not None:
            return configured
        self._sequence += 1
        return GuacamoleLaunch(guacamole_session_id=f"synthetic-guac-session-{self._sequence}")


__all__ = [
    "FakeGuacamoleProvider",
    "GuacamoleFailureReason",
    "GuacamoleLaunch",
    "GuacamoleProvider",
    "GuacamoleProviderError",
    "UnavailableGuacamoleProvider",
]
