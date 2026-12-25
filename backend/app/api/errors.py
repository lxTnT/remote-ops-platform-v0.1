from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.security_audit import audit_denial

logger = logging.getLogger(__name__)


class AppError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def error_response(status_code: int, code: str, message: str, details: Any = None) -> JSONResponse:
    response = JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "details": details}},
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _safe_validation_details(
    errors: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Remove submitted values from validation errors before returning them."""

    return [
        {key: value for key, value in error.items() if key not in {"input", "ctx"}}
        for error in errors
    ]


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code in (403, 404):
            audit_denial(_request, exc.code)
        return error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return error_response(
            422,
            "VALIDATION_ERROR",
            "Request validation failed",
            _safe_validation_details(exc.errors()),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
        return error_response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        del request
        # Keep provider/SQL/URL details out of production logs.  Debug mode
        # may opt into a traceback locally, but the default record is only a
        # stable exception class for correlation without secret leakage.
        if logger.isEnabledFor(logging.DEBUG):
            logger.exception("Unhandled API exception type=%s", type(exc).__name__)
        else:
            logger.error("Unhandled API exception type=%s", type(exc).__name__)
        return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred")
