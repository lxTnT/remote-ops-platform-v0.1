"""Narrow Guacamole handoff adapter.

The adapter deliberately does not know Guacamole's private HTTP/admin API.  The
1.6.0 custom-auth and Listener extension POC supplies a compatible implementation
in P2-003B.  Until then the default adapter fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


class GuacamoleAdapterError(Exception):
    """Stable adapter failure without upstream detail."""


@dataclass(frozen=True)
class HandoffRequest:
    connection_id: str
    lease_id: UUID
    launch_reference: str
    browser_session_id: UUID
    operation: str


@dataclass(frozen=True)
class HandoffResult:
    """Fixed allowlisted path returned by the future extension adapter."""

    location: str


class GuacamoleAdapter(Protocol):
    def handoff(self, request: HandoffRequest) -> HandoffResult:
        """Return a fixed Guacamole browser path for one approved session."""


class DeferredGuacamoleAdapter:
    def handoff(self, request: HandoffRequest) -> HandoffResult:
        del request
        raise GuacamoleAdapterError("adapter_not_ready")


class FixedPathGuacamoleAdapter:
    """Return the one browser entry path served by the controlled edge.

    Connection selection is deliberately performed by the production
    Guacamole extension after the redirect.  This adapter never receives or
    returns a target URL, query string, fragment, credential, or Guacamole
    management token.
    """

    def __init__(self, location: str) -> None:
        if (
            not location.startswith("/")
            or location.startswith("//")
            or "\\" in location
            or "?" in location
            or "#" in location
            or "://" in location
        ):
            raise ValueError("location must be a fixed same-origin path")
        self.location = location

    def handoff(self, request: HandoffRequest) -> HandoffResult:
        del request
        return HandoffResult(location=self.location)


class FakeGuacamoleAdapter:
    """Deterministic adapter for contract tests only."""

    def __init__(self, location: str = "/guacamole/") -> None:
        if (
            not location.startswith("/")
            or location.startswith("//")
            or "\\" in location
            or "?" in location
            or "#" in location
            or "://" in location
        ):
            raise ValueError("fake location must be a fixed path")
        self.location = location
        self.calls: list[HandoffRequest] = []

    def handoff(self, request: HandoffRequest) -> HandoffResult:
        self.calls.append(request)
        return HandoffResult(location=self.location)
