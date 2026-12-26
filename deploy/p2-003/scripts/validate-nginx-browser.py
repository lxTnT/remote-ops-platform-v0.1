#!/usr/bin/env python3
"""Validate the selected P2-003 browser-facing Nginx contract.

The validator is intentionally standard-library-only and safe to run before
containers start.  It checks the active company-host configuration rather than
trusting the selected template name alone.  It never prints configuration
contents because the server name and paths are controlled deployment data.
"""

from __future__ import annotations

import sys
from pathlib import Path


TRANSPORT_MODES = ("http", "https")
ROUTE_MARKERS = (
    "location = /api/health",
    "location ^~ /api/",
    "location ^~ /p2-003e/",
    "location ^~ /v1/browser/",
    "location ^~ /guacamole/",
    "location /",
)


def _fail(message: str) -> None:
    raise ValueError(message)


def validate(path: Path, *, mode: str) -> None:
    if mode not in TRANSPORT_MODES:
        _fail("browser Nginx validator received an unknown transport mode")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError("browser Nginx configuration is not readable") from error

    lines = [line.strip() for line in text.splitlines()]
    if mode == "http":
        if "listen 80;" not in lines:
            _fail("HTTP browser Nginx configuration must listen on port 80")
        if any(line.startswith("listen 443") for line in lines):
            _fail("HTTP browser Nginx configuration must not listen on HTTPS")
        if any(line.startswith("ssl_certificate") for line in lines):
            _fail("HTTP browser Nginx configuration must not require browser TLS files")
    else:
        if "listen 443 ssl http2;" not in lines:
            _fail("HTTPS browser Nginx configuration must listen with TLS on port 443")
        if not any(line.startswith("ssl_certificate ") for line in lines):
            _fail("HTTPS browser Nginx configuration must declare a certificate")
        if not any(line.startswith("ssl_certificate_key ") for line in lines):
            _fail("HTTPS browser Nginx configuration must declare a certificate key")

    expected_forwarded_proto = f"proxy_set_header X-Forwarded-Proto {mode};"
    opposite_mode = "https" if mode == "http" else "http"
    if text.count(expected_forwarded_proto) != 6:
        _fail("browser Nginx configuration must set the selected X-Forwarded-Proto on six routes")
    if f"proxy_set_header X-Forwarded-Proto {opposite_mode};" in text:
        _fail("browser Nginx configuration contains the opposite X-Forwarded-Proto")

    if "proxy_ssl_verify off" in text:
        _fail("proxy_ssl_verify off is forbidden")
    if (lines.count("proxy_set_header X-Real-IP $remote_addr;") != 6
            or lines.count("proxy_set_header X-Forwarded-For $remote_addr;") != 6
            or any("$proxy_add_x_forwarded_for" in line for line in lines)):
        _fail("browser edge must replace forwarded addresses")
    safe_format = ("log_format remote_ops_safe '$time_iso8601 route=$remote_ops_route "
                   "status=$status upstream=$upstream_status elapsed=$request_time "
                   "bytes=$body_bytes_sent';")
    if (safe_format not in lines or "return 404;" not in lines
            or lines.count("access_log /var/log/nginx/remote-ops.access.log remote_ops_safe;")
            != lines.count("server {")
            or lines.count("error_log /dev/null;") != lines.count("server {")
            or sum(line.startswith("access_log ") for line in lines) != lines.count("server {")):
        _fail("browser edge requires sanitized status logging")
    if text.count("proxy_ssl_verify on;") != 4:
        _fail("API/Gateway browser upstreams must keep four internal TLS verification directives")
    if text.count("proxy_ssl_trusted_certificate ") != 4:
        _fail("API/Gateway browser upstreams must name the internal CA bundle")
    if text.count("proxy_pass https://127.0.0.1:") != 4:
        _fail("API/Gateway browser upstreams must remain loopback HTTPS")

    for marker in ROUTE_MARKERS:
        if marker not in text:
            _fail("browser Nginx route contract is incomplete")
    for marker in (
        "proxy_set_header Upgrade $http_upgrade;",
        "proxy_set_header Connection $remote_ops_connection_upgrade;",
        "proxy_buffering off;",
    ):
        if marker not in text:
            _fail("Guacamole WebSocket proxy contract is incomplete")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: validate-nginx-browser.py MODE CONFIG_FILE", file=sys.stderr)
        return 2
    try:
        validate(Path(argv[2]), mode=argv[1])
    except ValueError as error:
        print(f"browser Nginx contract rejected: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
