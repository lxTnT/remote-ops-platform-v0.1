from __future__ import annotations

import hashlib
import json
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.client import HTTPResponse
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from pydantic import ValidationError

from app.canonical import canonical_json_bytes
from app.collaboration_schemas import (
    CollaborationAuthorization,
    CollaborationClosed,
    CollaborationOwnerTimeout,
)
from app.collaboration_transfer import START_PRESENT
from app.config import Settings
from app.errors import GatewayError
from app.schemas import (
    AuthorizeResponse,
    CommitResponse,
    GuestEndpointResponse,
    Operation,
    TransferPolicyResponse,
    TransferStatusResponse,
)
from app.store import DISCONNECT_REVOKE_PENDING

LEASE_SCOPED_CONTROL_ERRORS = frozenset(
    {
        "LEASE_TRANSFER_NOT_ACTIVE",
        "GUACAMOLE_LAUNCH_NOT_ACTIVE",
        "GUACAMOLE_BROWSER_SESSION_REVOKED",
        "HOSPITAL_ACCESS_REVOKED",
    }
)


@dataclass(frozen=True)
class EventSendResult:
    status_code: int


class _NoRedirectHandler(HTTPRedirectHandler):
    """Fail closed if the internal control API asks us to change hosts."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        del args, kwargs
        return None


def _open_without_redirect(request: Request, *, timeout: float) -> HTTPResponse:
    """Open one control request without following a 3xx response."""

    return cast(HTTPResponse, build_opener(_NoRedirectHandler()).open(request, timeout=timeout))


class ControlClient:
    """Narrow API client for control and lifecycle endpoints."""

    def __init__(
        self,
        settings: Settings,
        *,
        opener: Callable[..., HTTPResponse] | None = None,
    ) -> None:
        self.settings = settings
        self._opener = opener or _open_without_redirect

    def _json(
        self,
        path: str,
        payload: Mapping[str, object],
        *,
        key: str,
        canonical: bool = False,
    ) -> dict[str, object]:
        endpoint = urljoin(str(self.settings.api_base_url).rstrip("/") + "/", path.lstrip("/"))
        request = Request(
            endpoint,
            data=canonical_json_bytes(payload)
            if canonical
            else json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                key: self.settings.control_key.get_secret_value()
                if key == "X-Guacamole-Control-Key"
                else self.settings.event_key.get_secret_value(),
            },
        )
        try:
            timeout = self.settings.api_timeout_seconds
            if path == "/api/v1/guacamole/guest-endpoint":
                # One live guest query, not a configuration lookup. Preserve a
                # bounded budget below the extension's independent 10 s limit.
                timeout = 8.0
            with self._opener(request, timeout=timeout) as response:
                body = json.loads(response.read(64 * 1024).decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("control API response is not an object")
                return body
        except HTTPError as exc:
            if 300 <= exc.code < 400:
                raise GatewayError(
                    "CONTROL_API_REDIRECT", "Control API redirect was rejected", 503
                ) from exc
            status = 409 if exc.code == 409 else 503 if exc.code >= 500 else exc.code
            try:
                error_body = json.loads(exc.read(64 * 1024).decode("utf-8"))
            except (OSError, ValueError, UnicodeError):
                error_body = None
            error = error_body.get("error") if isinstance(error_body, dict) else None
            error_code = error.get("code") if isinstance(error, dict) else None
            if error_code in {
                "EVENT_STATE_UNKNOWN",
                "COMMIT_RESULT_UNKNOWN",
                "HOSPITAL_ACCESS_RELEASE_PENDING",
            }:
                raise GatewayError(
                    str(error_code), "Control API event state is unknown", 503
                ) from exc
            if error_code in {
                "EVENT_PAYLOAD_CONFLICT",
                "EVENT_ID_CONFLICT",
                "REMOTE_EVENT_AFTER_TERMINAL_DISCONNECT",
                "EVENT_SCHEMA_VERSION_REQUIRED",
                "REMOTE_EVENT_UNAUTHORIZED",
            }:
                raise GatewayError(
                    str(error_code), "Control API rejected the remote event", status
                ) from exc
            if (
                path == "/api/v1/guacamole/events/disconnect"
                and payload.get("canonicalization_version") == "v1"
                and exc.code == 409
                and error_code == DISCONNECT_REVOKE_PENDING
            ):
                raise GatewayError(
                    DISCONNECT_REVOKE_PENDING, "Current release revocation is still pending", 409
                ) from exc
            if (
                path == "/api/v1/guacamole/events/transfer"
                and exc.code == 409
                and error_code == START_PRESENT
            ):
                raise GatewayError(
                    START_PRESENT, "Transfer start is no longer admissible", 409
                ) from exc
            if path == "/api/v1/guacamole/transfer-status" and exc.code == 409:
                error = error_body.get("error") if isinstance(error_body, dict) else None
                error_code = error.get("code") if isinstance(error, dict) else None
                if error_code in LEASE_SCOPED_CONTROL_ERRORS:
                    raise GatewayError(
                        str(error_code),
                        "Control API rejected the lease transfer context",
                        409,
                        failure_scope="LEASE",
                    ) from exc
            if key == "X-Guacamole-Control-Key" and exc.code == 401:
                raise GatewayError(
                    "GUACAMOLE_CONTROL_UNAUTHORIZED", "Gateway control is unauthorized", 401
                ) from exc
            raise GatewayError(
                "CONTROL_API_UNAVAILABLE", "Control API request failed", status
            ) from exc
        except TimeoutError as exc:
            raise GatewayError(
                "CONTROL_API_UNAVAILABLE", "Control API request failed", 503
            ) from exc
        except (URLError, ssl.SSLError, OSError, ValueError, UnicodeError) as exc:
            raise GatewayError(
                "CONTROL_API_UNAVAILABLE", "Control API request failed", 503
            ) from exc

    def collaboration_authorization(
        self, *, collaboration_id: UUID, lease_id: UUID, launch_reference: str
    ) -> CollaborationAuthorization:
        body = self._json(
            "/api/v1/guacamole/collaboration/authorization",
            {
                "collaboration_id": str(collaboration_id),
                "lease_id": str(lease_id),
                "launch_reference": launch_reference,
            },
            key="X-Guacamole-Control-Key",
        )
        try:
            return CollaborationAuthorization.model_validate(body)
        except ValidationError as error:
            raise GatewayError(
                "COLLABORATION_CONTROL_INVALID", "Collaboration authorization was rejected", 503
            ) from error

    def hospital_access_permitted(
        self, *, lease_id: UUID, launch_reference: str, browser_session_digest: str,
        authorization_id: UUID, ticket_digest: str,
    ) -> bool:
        body = self._json(
            "/api/v1/guacamole/hospital-access-status",
            {
                "lease_id": str(lease_id),
                "launch_reference": launch_reference,
                "browser_session_digest": browser_session_digest,
                "authorization_id": str(authorization_id),
                "ticket_digest": ticket_digest,
            },
            key="X-Guacamole-Control-Key",
        )
        if body.get("enforced") is not True or type(body.get("permitted")) is not bool:
            raise GatewayError(
                "HOSPITAL_ACCESS_POLICY_UNAVAILABLE", "Hospital access policy is unavailable", 503
            )
        return body["permitted"] is True

    def collaboration_guest_joined(
        self, *, collaboration_id: UUID, lease_id: UUID, launch_reference: str,
        original_tunnel_id: UUID, epoch: int,
    ) -> None:
        body = self._json(
            "/api/v1/guacamole/collaboration/guest-joined",
            {
                "collaboration_id": str(collaboration_id),
                "lease_id": str(lease_id),
                "launch_reference": launch_reference,
                "original_tunnel_id": str(original_tunnel_id),
                "epoch": epoch,
            },
            key="X-Guacamole-Control-Key",
        )
        if body.get("acknowledged") is not True:
            raise GatewayError("COLLABORATION_CONTROL_INVALID", "Join not acknowledged", 503)

    def collaboration_owner_timeout(self, payload: CollaborationOwnerTimeout) -> None:
        body = self._json(
            "/api/v1/guacamole/collaboration/owner-timeout",
            payload.model_dump(mode="json"),
            key="X-Guacamole-Control-Key",
        )
        if body.get("acknowledged") is not True:
            raise GatewayError(
                "COLLABORATION_CONTROL_INVALID", "Owner timeout was not acknowledged", 503
            )

    def collaboration_closed(self, payload: CollaborationClosed) -> None:
        body = self._json(
            "/api/v1/guacamole/collaboration/closed",
            payload.model_dump(mode="json"),
            key="X-Guacamole-Control-Key",
        )
        if body.get("acknowledged") is not True:
            raise GatewayError(
                "COLLABORATION_CONTROL_INVALID", "Collaboration closure was not acknowledged", 503
            )

    def authorize(
        self,
        *,
        lease_id: UUID,
        launch_reference: str,
        redeem_attempt_id: UUID,
        operation: Operation,
    ) -> AuthorizeResponse:
        payload = {
            "endpoint_contract": "live-v1",
            "lease_id": str(lease_id),
            "launch_reference": launch_reference,
            "redeem_attempt_id": str(redeem_attempt_id),
            "operation": operation.value,
        }
        body = self._json(
            "/api/v1/guacamole/launch-authorizations", payload, key="X-Guacamole-Control-Key"
        )
        required = {
            "file_upload_enabled",
            "file_download_enabled",
            "file_transfer_label",
            "file_transfer_drive_name",
            "file_transfer_drive_path",
            "file_transfer_create_drive_path",
            "file_transfer_kill_switch_enabled",
            "connected_expires_at",
        }
        if not required <= body.keys():
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer contract is unavailable",
                503,
            )
        try:
            return AuthorizeResponse.model_validate(body)
        except ValidationError as exc:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer contract is invalid",
                503,
            ) from exc

    def guest_endpoint(
        self, *, request_id: UUID, lease_id: UUID, connection_id: str, launch_reference: str,
        catalog_digest: str, browser_session_digest: str, authorization_id: UUID, operation: str,
    ) -> GuestEndpointResponse:
        body = self._json(
            "/api/v1/guacamole/guest-endpoint",
            {
                "request_id": str(request_id),
                "lease_id": str(lease_id),
                "connection_id": connection_id,
                "launch_reference": launch_reference,
                "catalog_digest": catalog_digest,
                "browser_session_digest": browser_session_digest,
                "authorization_id": str(authorization_id),
                "operation": operation,
            },
            key="X-Guacamole-Control-Key",
        )
        try:
            return GuestEndpointResponse.model_validate(body)
        except ValidationError:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH", "Control API endpoint decision is invalid", 503
            ) from None

    def transfer_policy(self, *, lease_id: UUID, launch_reference: str) -> TransferPolicyResponse:
        body = self._json(
            "/api/v1/guacamole/transfer-policy",
            {"lease_id": str(lease_id), "launch_reference": launch_reference},
            key="X-Guacamole-Control-Key",
        )
        required = {
            "file_upload_enabled",
            "file_download_enabled",
            "file_transfer_label",
            "file_transfer_drive_name",
            "file_transfer_drive_path",
            "file_transfer_create_drive_path",
            "file_transfer_kill_switch_enabled",
        }
        if not required <= body.keys():
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer contract is unavailable",
                503,
            )
        try:
            return TransferPolicyResponse.model_validate(body)
        except ValidationError as exc:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer contract is invalid",
                503,
            ) from exc

    def transfer_status(self, *, lease_id: UUID, launch_reference: str) -> TransferStatusResponse:
        body = self._json(
            "/api/v1/guacamole/transfer-status",
            {"lease_id": str(lease_id), "launch_reference": launch_reference},
            key="X-Guacamole-Control-Key",
        )
        required = {
            "contract_version",
            "scope",
            "kill_switch_enabled",
            "state_version",
            "lease_transfer_allowed",
            "lease_status",
            "reason_code",
            "observed_at",
        }
        if required != body.keys():
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer status contract is unavailable",
                503,
            )
        try:
            status = TransferStatusResponse.model_validate(body)
        except ValidationError as exc:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer status contract is invalid",
                503,
            ) from exc
        if status.kill_switch_enabled and status.lease_transfer_allowed:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer status is contradictory",
                503,
            )
        if status.scope == "LEASE" and status.kill_switch_enabled:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer status scope is contradictory",
                503,
            )
        return status

    def commit(
        self,
        *,
        authorization_id: UUID,
        lease_id: UUID,
        launch_reference: str,
        browser_session_digest: str,
    ) -> CommitResponse:
        payload = {
            "endpoint_contract": "live-v1",
            "lease_id": str(lease_id),
            "launch_reference": launch_reference,
            "browser_session_digest": browser_session_digest,
        }
        return CommitResponse.model_validate(
            self._json(
                f"/api/v1/guacamole/launch-authorizations/{authorization_id}/commit",
                payload,
                key="X-Guacamole-Control-Key",
            )
        )

    def send_event(self, *, event_type: str, payload: dict[str, object]) -> EventSendResult:
        if payload.get("canonicalization_version") == "v1" and "payload_sha256" not in payload:
            payload = {
                **payload,
                "payload_sha256": hashlib.sha256(canonical_json_bytes(payload)).hexdigest(),
            }
        path = f"/api/v1/guacamole/events/{event_type}"
        body = self._json(path, payload, key="X-Guacamole-Event-Key", canonical=True)
        if not isinstance(body, dict):
            raise GatewayError("CONTROL_API_UNAVAILABLE", "Control API request failed", 503)
        return EventSendResult(status_code=200)
