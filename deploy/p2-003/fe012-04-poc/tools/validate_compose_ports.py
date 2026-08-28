#!/usr/bin/env python3
"""Fail closed unless the two POC HTTPS ports bind loopback exactly."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any


def _expected_port(service: dict[str, Any], *, published: int) -> dict[str, Any]:
    ports = service.get("ports")
    if not isinstance(ports, list) or len(ports) != 1:
        raise ValueError("each ingress service must expose exactly one port")
    port = ports[0]
    if not isinstance(port, dict):
        raise ValueError("Compose port record must be expanded JSON")
    if port.get("host_ip") != "127.0.0.1":
        raise ValueError("Guacamole and companion must bind loopback only")
    if int(port.get("target", -1)) != 8443:
        raise ValueError("POC ingress must target the internal HTTPS connector")
    if int(port.get("published", -1)) != published:
        raise ValueError("POC ingress published port does not match .env")
    if port.get("protocol", "tcp") != "tcp":
        raise ValueError("POC ingress must use TCP")
    return port


def validate_bindings(
    rendered: dict[str, Any], *, guacamole_port: int, companion_port: int
) -> None:
    services = rendered.get("services")
    if not isinstance(services, dict):
        raise ValueError("Compose services are missing")
    guacamole = services.get("guacamole")
    companion = services.get("companion")
    if not isinstance(guacamole, dict) or not isinstance(companion, dict):
        raise ValueError("Guacamole or companion service is missing")
    _expected_port(guacamole, published=guacamole_port)
    _expected_port(companion, published=companion_port)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--guacamole-port", required=True, type=int)
    parser.add_argument("--companion-port", required=True, type=int)
    args = parser.parse_args()
    try:
        rendered = json.load(sys.stdin)
        if not isinstance(rendered, dict):
            raise ValueError("Compose JSON root must be an object")
        validate_bindings(
            rendered,
            guacamole_port=args.guacamole_port,
            companion_port=args.companion_port,
        )
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"RESULT: FAIL\nREASON: {exc}", file=sys.stderr)
        return 1
    print("RESULT: PASS")
    print("REASON: Guacamole and companion HTTPS ingress is loopback-only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
