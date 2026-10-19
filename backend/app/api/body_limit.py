"""ASGI body limits for the resource-onboarding write endpoints."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import error_response
from app.onboarding_contract import MAX_REQUEST_BYTES

_OPERATIONS_PATH = "/api/v1/admin/resource-onboarding/operations"
_CONFIRM_SUFFIX = "/confirm"


def _is_onboarding_write(scope: Scope) -> bool:
    if scope.get("type") != "http" or scope.get("method") != "POST":
        return False
    path = scope.get("path")
    if path == _OPERATIONS_PATH:
        return True
    return (
        isinstance(path, str)
        and path.startswith(_OPERATIONS_PATH + "/")
        and path.endswith(_CONFIRM_SUFFIX)
    )


def _declared_length(headers: Iterable[tuple[bytes, bytes]]) -> int | None:
    for name, value in headers:
        if name.lower() != b"content-length":
            continue
        try:
            return int(value.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            return None
    return None


async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
    response = error_response(413, "REQUEST_TOO_LARGE", "Request body is too large")
    await response(scope, receive, send)


class ResourceOnboardingBodyLimitMiddleware:
    """Bound actual ASGI request bytes before FastAPI parses a write body.

    The middleware is intentionally limited to the two onboarding POST route
    shapes. It never logs or forwards an oversized body and does not rely on a
    caller-provided Content-Length value for the actual limit decision.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int = MAX_REQUEST_BYTES) -> None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> Any:
        if not _is_onboarding_write(scope):
            return await self.app(scope, receive, send)

        headers = scope.get("headers", [])
        declared = _declared_length(headers)
        if declared is not None and declared > self.max_bytes:
            await _too_large(scope, receive, send)
            return None

        body = bytearray()
        replay_messages: list[Message] = []
        received = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                replay_messages.append(message)
                break
            if message.get("type") != "http.request":
                replay_messages.append(message)
                break
            chunk = message.get("body", b"")
            if not isinstance(chunk, (bytes, bytearray, memoryview)):
                replay_messages.append(message)
                break
            chunk_size = len(chunk)
            received += chunk_size
            if received > self.max_bytes:
                await _too_large(scope, receive, send)
                return None
            body.extend(chunk)
            if not message.get("more_body", False):
                replay_messages.append(
                    {"type": "http.request", "body": bytes(body), "more_body": False}
                )
                break

        index = 0

        async def replay_receive() -> Message:
            nonlocal index
            if index < len(replay_messages):
                message = replay_messages[index]
                index += 1
                return message
            return {"type": "http.request", "body": b"", "more_body": False}

        return await self.app(scope, replay_receive, send)


__all__ = ["ResourceOnboardingBodyLimitMiddleware"]
