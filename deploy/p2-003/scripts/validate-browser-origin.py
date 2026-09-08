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
TRANSPORT_MODE_KEY = "BROWSER_TRANSPORT_MODE"
TRANSPORT_MODES = ("http", "https")
NGINX_TEMPLATE_KEY = "BROWSER_NGINX_TEMPLATE"
NGINX_CONFIG_KEY = "BROWSER_NGINX_CONFIG_FILE"
NGINX_TEMPLATES = {
    "http": "remote-ops-p2-003-http.conf.template",
    "https": "remote-ops-p2-003.conf.template",
}
PLACEHOLDER_MARKERS = ("<", ">", "REPLACE_WITH", "approved-browser-origin")


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if "=" not in raw_line:
            raise ValueError(f"malformed .env line {number}")
        key, value = raw_line.split("=", 1)
        key = key.strip()
        if not key or key in values:
            raise ValueError(f"duplicate or empty .env key on line {number}")
        values[key] = value
    return values


def validate_transport_mode(value: str) -> str:
    if value not in TRANSPORT_MODES:
        raise ValueError(f"{TRANSPORT_MODE_KEY} must be exactly http or https")
    return value


def validate_nginx_template(value: str, *, expected_mode: str) -> str:
    expected_template = NGINX_TEMPLATES[expected_mode]
    if value != expected_template:
        raise ValueError(
            f"Nginx template must be {expected_template} for {expected_mode} browser transport"
        )
    return value


def validate_origin(value: str, key: str, *, expected_scheme: str) -> str:
    if not value:
        raise ValueError(f"{key} is empty")
    if value != value.strip() or any(marker in value for marker in PLACEHOLDER_MARKERS):
        raise ValueError(f"{key} contains a placeholder or surrounding whitespace")
    parsed = urlsplit(value)
    if parsed.scheme != expected_scheme or not parsed.hostname:
        raise ValueError(f"{key} must use the selected browser transport mode")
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
    if TRANSPORT_MODE_KEY not in values:
        raise ValueError(f"missing browser transport mode: {TRANSPORT_MODE_KEY}")
    transport_mode = validate_transport_mode(values[TRANSPORT_MODE_KEY])
    if NGINX_TEMPLATE_KEY not in values:
        raise ValueError(f"missing browser Nginx template: {NGINX_TEMPLATE_KEY}")
    validate_nginx_template(values[NGINX_TEMPLATE_KEY], expected_mode=transport_mode)
    if not values.get(NGINX_CONFIG_KEY):
        raise ValueError(f"missing browser Nginx config path: {NGINX_CONFIG_KEY}")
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

    cors_origin = validate_origin(
        cors_origins[0], "APP_CORS_ORIGINS[0]", expected_scheme=transport_mode
    )
    allowed_origins = json.loads(values["GATEWAY_BROWSER_ALLOWED_ORIGINS"])
    if (
        not isinstance(allowed_origins, list)
        or len(allowed_origins) != 1
        or not isinstance(allowed_origins[0], str)
    ):
        raise ValueError("GATEWAY_BROWSER_ALLOWED_ORIGINS must contain exactly one origin")
    allowed_origin = validate_origin(
        allowed_origins[0],
        "GATEWAY_BROWSER_ALLOWED_ORIGINS[0]",
        expected_scheme=transport_mode,
    )
    guacamole_origin = validate_origin(
        values["GATEWAY_GUACAMOLE_BROWSER_ORIGIN"],
        "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
        expected_scheme=transport_mode,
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
