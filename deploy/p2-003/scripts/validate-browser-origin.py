#!/usr/bin/env python3
"""Validate the P2-003 browser-origin configuration contract.

This deliberately uses only the Python standard library so the host preflight
can run before any application image is started.  It never prints origin
values: the company origin is controlled data and diagnostics must remain
safe to return as evidence.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit


ORIGIN_KEYS = (
    "APP_CORS_ORIGINS",
    "GATEWAY_BROWSER_ALLOWED_ORIGINS",
    "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
)
PLACEHOLDER_MARKERS = ("<", ">", "REPLACE_WITH", "approved-browser-origin")


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"malformed .env line {number}")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in values:
            raise ValueError(f"duplicate or empty .env key on line {number}")
        values[key] = value.strip()
    return values


def validate_origin(value: str, key: str) -> str:
    if not value:
        raise ValueError(f"{key} is empty")
    if value != value.strip() or any(marker in value for marker in PLACEHOLDER_MARKERS):
        raise ValueError(f"{key} contains a placeholder or surrounding whitespace")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"{key} must be an HTTPS origin")
    if (
        parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"{key} must not contain credentials, path, query, or fragment")
    try:
        port = parsed.port
        if port is not None and not 1 <= port <= 65_535:
            raise ValueError("port is out of range")
    except ValueError as error:
        raise ValueError(f"{key} has an invalid port") from error
    return value


def validate(path: Path) -> None:
    values = load_env(path)
    missing = [key for key in ORIGIN_KEYS if key not in values]
    if missing:
        raise ValueError("missing browser-origin key: " + ", ".join(missing))

    try:
        cors_origins = json.loads(values["APP_CORS_ORIGINS"])
    except json.JSONDecodeError as error:
        raise ValueError("APP_CORS_ORIGINS must be a JSON array") from error
    if (
        not isinstance(cors_origins, list)
        or len(cors_origins) != 1
        or not isinstance(cors_origins[0], str)
    ):
        raise ValueError("APP_CORS_ORIGINS must contain exactly one origin")

    cors_origin = validate_origin(cors_origins[0], "APP_CORS_ORIGINS[0]")
    allowed_origins = json.loads(values["GATEWAY_BROWSER_ALLOWED_ORIGINS"])
    if (
        not isinstance(allowed_origins, list)
        or len(allowed_origins) != 1
        or not isinstance(allowed_origins[0], str)
    ):
        raise ValueError("GATEWAY_BROWSER_ALLOWED_ORIGINS must contain exactly one origin")
    allowed_origin = validate_origin(allowed_origins[0], "GATEWAY_BROWSER_ALLOWED_ORIGINS[0]")
    guacamole_origin = validate_origin(
        values["GATEWAY_GUACAMOLE_BROWSER_ORIGIN"],
        "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
    )
    if not (cors_origin == allowed_origin == guacamole_origin):
        raise ValueError("browser-origin values must match exactly")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: validate-browser-origin.py .env", file=sys.stderr)
        return 2
    try:
        validate(Path(argv[1]))
    except (OSError, ValueError) as error:
        print(f"browser-origin contract rejected: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
