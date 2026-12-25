from __future__ import annotations

import logging
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


def _safe_server_error(record: logging.LogRecord) -> bool:
    # ASGI may rethrow an error after the sanitized handler returns. Do not
    # let the server's second handler print a request, SQL values or ticket.
    if record.exc_info or record.exc_text or record.stack_info:
        record.msg, record.args = "Gateway request failed", ()
        record.exc_info = record.exc_text = record.stack_info = None
    return True


logging.getLogger("uvicorn.error").addFilter(_safe_server_error)

SAFE_DIAGNOSTIC_REASONS = frozenset(
    {
        "TICKET_NOT_FOUND",
        "BROWSER_SESSION_MISMATCH",
        "TICKET_NOT_CONSUMED",
        "TICKET_HANDOFF_MISSING",
        "LAUNCH_NOT_FOUND",
        "LAUNCH_NOT_ISSUED",
        "LAUNCH_EXPIRED",
        "OPERATION_INVALID",
        "EVENT_LOCK_CONFLICT",
        "TICKET_CONTEXT_MISMATCH",
        "CROSS_LEASE_TUNNEL",
        "REVOKED_EVENT_ORDER",
        "TERMINAL_DISCONNECT_ORDER",
        "EVENT_PAYLOAD_CONFLICT",
    }
)


class GatewayError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int,
        *,
        diagnostic_reason: str | None = None,
        diagnostic_tunnel_hash: str | None = None,
        failure_scope: Literal["LEASE", "GLOBAL"] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.diagnostic_reason = diagnostic_reason
        self.diagnostic_tunnel_hash = diagnostic_tunnel_hash
        self.failure_scope = failure_scope


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "details": None}},
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(GatewayError)
    async def handle_gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
        # A 409 at the extension seam is an intentional fail-closed result,
        # not a generic transport failure.  Record only the stable error code
        # and route so controlled operators can distinguish replay, revocation
        # and cross-lease conflicts without logging tickets, cookies or IDs.
        if request.url.path == "/v1/extension/events" and exc.status_code == 409:
            reason = (
                exc.diagnostic_reason
                if exc.diagnostic_reason in SAFE_DIAGNOSTIC_REASONS
                else "UNCLASSIFIED"
            )
            tunnel_hash = exc.diagnostic_tunnel_hash
            if (
                tunnel_hash is not None
                and len(tunnel_hash) == 12
                and all(character in "0123456789abcdef" for character in tunnel_hash)
            ):
                logger.warning(
                    "EXTENSION_EVENT_REJECTED reason=%s tunnel_hash=%s",
                    reason,
                    tunnel_hash,
                )
            else:
                logger.warning("EXTENSION_EVENT_REJECTED reason=%s", reason)
        elif (
            request.url.path == "/v1/extension/events"
            and exc.status_code >= 500
            and exc.diagnostic_reason == "EVENT_LOCK_CONFLICT"
        ):
            # A temporary advisory-lock collision is retryable by the
            # extension.  Keep this alert fixed and redacted: no ticket,
            # cookie, lease, tunnel ID or upstream exception is emitted.
            logger.warning("EXTENSION_EVENT_RETRYABLE reason=EVENT_LOCK_CONFLICT")
        return error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, _exc: RequestValidationError) -> JSONResponse:
        # The revoke seam deliberately collapses malformed payloads into the
        # same fixed conflict as other unsafe revoke attempts.  This prevents
        # callers from using FastAPI's 422 details as an oracle while leaving
        # strict validation and 422 semantics intact for every other route.
        if request.url.path == "/v1/launches/revoke":
            return error_response(
                409,
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
            )
        return error_response(422, "VALIDATION_ERROR", "Request validation failed")

    @app.exception_handler(StarletteHTTPException)
    async def handle_http(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
        return error_response(exc.status_code, code, "Request failed")

    @app.exception_handler(Exception)
    async def handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        # Log only the exception class.  Upstream exception text can contain a
        # URL, response body, or other sensitive transport detail.
        logger.error("Unhandled gateway exception type=%s", type(exc).__name__)
        return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred")
