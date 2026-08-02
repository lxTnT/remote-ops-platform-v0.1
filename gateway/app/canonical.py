"""Canonical JSON encoding shared by the outbox and control client.

Outbox rows may be claimed by a fresh worker process after a restart.  The
bytes sent on every retry must therefore be derived from the persisted
payload, rather than from whichever mapping insertion order happened to be
present in memory.
"""

from __future__ import annotations

import json
from typing import Any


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
