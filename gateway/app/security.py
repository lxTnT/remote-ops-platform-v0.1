from __future__ import annotations

import hashlib
import hmac
import secrets
from base64 import urlsafe_b64encode
from uuid import UUID


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_opaque() -> str:
    return secrets.token_urlsafe(32)


def derived_opaque(secret: str, label: str) -> str:
    """Derive a replayable opaque bearer from a runtime Secret.

    Only its digest is persisted.  The HMAC output is URL-safe and cannot be
    interpreted by a browser or Guacamole extension as a target identifier.
    """

    return (
        urlsafe_b64encode(hmac.new(secret.encode(), label.encode(), hashlib.sha256).digest())
        .decode()
        .rstrip("=")
    )


def valid_uuid(value: str) -> UUID:
    return UUID(value)


def constant_time_equals(value: str | None, expected: str) -> bool:
    return value is not None and hmac.compare_digest(value, expected)
