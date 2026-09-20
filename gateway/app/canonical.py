"""Canonical JSON encoding shared by the outbox and control client.

Outbox rows may be claimed by a fresh worker process after a restart.  The
bytes sent on every retry must therefore be derived from the persisted
payload, rather than from whichever mapping insertion order happened to be
present in memory.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from uuid import UUID


def canonical_json_bytes(value: Any) -> bytes:
    """Return deterministic UTF-8 JSON bytes for a persisted payload."""

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def canonical_json_text(value: Any) -> str:
    """Return the exact text form used for the database outbox body."""

    return canonical_json_bytes(value).decode("utf-8")


CANONICALIZATION_VERSION = "v1"
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _event_string(value: str, *, field: str) -> str:
    """Validate an event identity string without changing its bytes."""

    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    if any(ord(character) < 0x20 for character in value):
        raise ValueError(f"{field} contains a control character")
    if value[0] in " \t" or value[-1] in " \t":
        raise ValueError(f"{field} has surrounding whitespace")
    return value


def canonical_event_body(
    *,
    event_id: UUID,
    event_type: str,
    lease_id: UUID,
    connection_id: str,
    launch_reference: str,
    guacamole_session_id: str,
    ticket_digest: str,
    browser_session_digest: str,
    disconnect_reason: str | None = None,
) -> dict[str, object]:
    """Build the v1 event body whose hash is sent in the transport envelope.

    ``payload_sha256`` is deliberately excluded from the persisted body.  It
    is transport metadata calculated from this exact mapping.
    """

    normalized_type = _event_string(event_type, field="event_type")
    if normalized_type not in {"CONNECT", "DISCONNECT"}:
        raise ValueError("event_type must be CONNECT or DISCONNECT")
    for name, value in (
        ("connection_id", connection_id),
        ("launch_reference", launch_reference),
        ("guacamole_session_id", guacamole_session_id),
    ):
        _event_string(value, field=name)
        if len(value) > 255:
            raise ValueError(f"{name} exceeds 255 characters")
    if not _DIGEST_RE.fullmatch(ticket_digest) or not _DIGEST_RE.fullmatch(browser_session_digest):
        raise ValueError("event digests must be lowercase SHA-256 hex")
    body: dict[str, object] = {
        "event_id": str(event_id).lower(),
        "event_type": normalized_type,
        "lease_id": str(lease_id).lower(),
        "connection_id": connection_id,
        "launch_reference": launch_reference,
        "guacamole_session_id": guacamole_session_id,
        "ticket_digest": ticket_digest,
        "browser_session_digest": browser_session_digest,
        "canonicalization_version": CANONICALIZATION_VERSION,
    }
    if normalized_type == "DISCONNECT":
        if disconnect_reason is not None:
            _event_string(disconnect_reason, field="disconnect_reason")
            if len(disconnect_reason) > 64:
                raise ValueError("disconnect_reason exceeds 64 characters")
        body["disconnect_reason"] = disconnect_reason
    elif disconnect_reason is not None:
        raise ValueError("disconnect_reason is only valid for DISCONNECT")
    return body


def canonical_event_hash(body: dict[str, object]) -> str:
    """Return the lowercase SHA-256 digest for a v1 persisted body."""

    return hashlib.sha256(canonical_json_bytes(body)).hexdigest()
