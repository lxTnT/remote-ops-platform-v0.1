"""Authenticated, bounded transport for collaboration commands and handoffs."""

from __future__ import annotations

import json
import re
from typing import Literal
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request
from uuid import UUID

from pydantic import BaseModel, Field, StrictBool, ValidationError

from app.api.errors import AppError
from app.guacamole.provider import (
    GuacamoleProviderError,
    HttpGuacamoleGatewayProvider,
    _safe_gateway_url,
)

Member = Literal["owner", "guest"]
CommandKind = Literal["prepare", "inspect", "grant", "control", "leave", "stop"]
GatewayState = Literal["preparing", "active", "switching", "stopping", "closed", "unknown"]


class Command(BaseModel):
    kind: CommandKind
    collaboration_id: UUID
    operation_id: UUID
    lease_id: UUID
    launch_reference: str
    original_tunnel_id: str
    actor: Member
    expected_epoch: int | None = None
    target: Member | None = None
    stop_generation: UUID | None = None


class Snapshot(BaseModel):
    state: GatewayState
    epoch: int = Field(ge=0)
    revision: int = Field(ge=0)
    operation_observed: bool = False
    writer: Member | None = None
    grant_reference: UUID | None = None
    stop_generation: UUID | None = None
    stop_operation_id: UUID | None = None
    runtime_generation: UUID | None = None
    witness_id: UUID | None = None
    owner_timed_out: StrictBool = False
    presence: Literal["owner", "both", "away"] | None = None
    owner_remaining_ms: int | None = Field(default=None, ge=0, le=120000)


class Handoff(BaseModel):
    browser_ticket: str = Field(min_length=16, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")
    browser_session: str = Field(min_length=16, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")
    max_age_seconds: int = Field(ge=1, le=86400)


class CollaborationGateway(HttpGuacamoleGatewayProvider):
    def _post(self, suffix: str, body: dict[str, object]) -> bytes:
        gateway_url = self._settings.guacamole_gateway_url
        gateway_key = self._settings.guacamole_gateway_key
        if gateway_url is None or gateway_key is None:
            raise AppError(
                "COLLABORATION_GATEWAY_UNAVAILABLE", "Collaboration Gateway unavailable", 503
            )
        try:
            parsed = urlsplit(_safe_gateway_url(gateway_url))
            request = Request(
                urlunsplit(("https", parsed.netloc, "/v1/collaboration/" + suffix, "", "")),
                data=json.dumps(body, separators=(",", ":")).encode("utf-8"),
                method="POST",
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-Remote-Ops-Gateway-Key": gateway_key.get_secret_value(),
                },
            )
            with self._opener(
                request,
                timeout=self._settings.guacamole_gateway_timeout_seconds,
                context=self._configured_ssl_context(),
            ) as response:
                result = response.read(self._max_response_bytes + 1)
            if len(result) <= self._max_response_bytes:
                return result
        except HTTPError as exc:
            if exc.code == 409:
                code = "COLLABORATION_CONTROL_CONFLICT"
                try:
                    error = json.loads(exc.read(4096))
                    if (
                        isinstance(error, dict)
                        and isinstance(error.get("error"), dict)
                        and error["error"].get("code")
                        in {
                            "COLLABORATION_BROWSER_CONFLICT",
                            "COLLABORATION_ORIGINAL_NOT_OPEN",
                        }
                    ):
                        code = error["error"]["code"]
                except (OSError, ValueError):
                    pass
                raise AppError(
                    code, "Collaboration state conflicts with the requested action", 409
                ) from None
        except (OSError, ValueError, GuacamoleProviderError):
            pass
        raise AppError(
            "COLLABORATION_GATEWAY_UNAVAILABLE", "Collaboration Gateway unavailable", 503
        )

    def operation(self, command: Command) -> Snapshot:
        try:
            return Snapshot.model_validate_json(
                self._post("operations", command.model_dump(mode="json", exclude_none=True))
            )
        except ValidationError:
            raise AppError(
                "COLLABORATION_GATEWAY_UNAVAILABLE", "Collaboration Gateway unavailable", 503
            ) from None

    def browser_handoff(self, grant_reference: UUID, browser_session: str | None) -> Handoff:
        if browser_session and not re.fullmatch(r"[A-Za-z0-9_-]{16,512}", browser_session):
            raise AppError("COLLABORATION_BROWSER_CONFLICT", "Browser session is unavailable", 409)
        try:
            return Handoff.model_validate_json(
                self._post(
                    "browser-handoff",
                    {"grant_reference": str(grant_reference), "browser_session": browser_session},
                )
            )
        except ValidationError:
            raise AppError(
                "COLLABORATION_GATEWAY_UNAVAILABLE", "Collaboration Gateway unavailable", 503
            ) from None
