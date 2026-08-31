#!/usr/bin/env python3
"""Validate that FE012-04 loopback ports belong to the exact POC containers."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


PROJECT = "remote-ops-fe012-04-poc-v0-5-5-rc3"
INGRESSES = {
    "companion": "remote-ops-fe012-04-poc-v0-5-5-rc3-companion-ingress",
    "guacamole": "remote-ops-fe012-04-poc-v0-5-5-rc3-guacamole-ingress",
}
EXPECTED_NETWORKS = {
    "companion": {
        "remote-ops-fe012-04-poc-v0-5-5-rc3-extension-control",
        INGRESSES["companion"],
    },
    "guacamole": {
        "remote-ops-fe012-04-poc-v0-5-5-rc3-guac-backend",
        "remote-ops-fe012-04-poc-v0-5-5-rc3-db",
        "remote-ops-fe012-04-poc-v0-5-5-rc3-extension-control",
        INGRESSES["guacamole"],
    },
}


class IngressValidationError(ValueError):
    """Raised when runtime ingress cannot be attributed to this POC stack."""


def _single_record(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise IngressValidationError(f"{label} inspect is unavailable or invalid") from exc
    if not isinstance(payload, list) or len(payload) != 1 or not isinstance(payload[0], dict):
        raise IngressValidationError(f"{label} inspect must contain exactly one record")
    return payload[0]


def _validate_container(
    record: dict[str, Any], *, service: str, expected_id: str, host_port: int
) -> None:
    if record.get("Id") != expected_id:
        raise IngressValidationError(f"{service} inspect does not match the Compose container ID")
    state = record.get("State")
    if not isinstance(state, dict) or state.get("Running") is not True:
        raise IngressValidationError(f"{service} container is not running")
    config = record.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    if not isinstance(labels, dict):
        raise IngressValidationError(f"{service} Compose labels are missing")
    if labels.get("com.docker.compose.project") != PROJECT:
        raise IngressValidationError(f"{service} belongs to a different Compose project")
    if labels.get("com.docker.compose.service") != service:
        raise IngressValidationError(f"{service} service label is not exact")

    network_settings = record.get("NetworkSettings")
    if not isinstance(network_settings, dict):
        raise IngressValidationError(f"{service} network settings are missing")
    networks = network_settings.get("Networks")
    if not isinstance(networks, dict) or set(networks) != EXPECTED_NETWORKS[service]:
        raise IngressValidationError(f"{service} runtime network membership is not exact")
    ports = network_settings.get("Ports")
    if not isinstance(ports, dict):
        raise IngressValidationError(f"{service} runtime port bindings are missing")
    bindings = ports.get("8443/tcp")
    expected = [{"HostIp": "127.0.0.1", "HostPort": str(host_port)}]
    if bindings != expected:
        raise IngressValidationError(f"{service} loopback port is not owned by this container")


def validate(
    companion: dict[str, Any],
    guacamole: dict[str, Any],
    companion_ingress: dict[str, Any],
    guacamole_ingress: dict[str, Any],
    *,
    companion_id: str,
    guacamole_id: str,
    companion_port: int,
    guacamole_port: int,
) -> None:
    _validate_container(
        companion,
        service="companion",
        expected_id=companion_id,
        host_port=companion_port,
    )
    _validate_container(
        guacamole,
        service="guacamole",
        expected_id=guacamole_id,
        host_port=guacamole_port,
    )
    for service, ingress, expected_id in (
        ("companion", companion_ingress, companion_id),
        ("guacamole", guacamole_ingress, guacamole_id),
    ):
        if ingress.get("Name") != INGRESSES[service]:
            raise IngressValidationError(f"{service} ingress network name is not versioned and exact")
        if ingress.get("Internal") is not False:
            raise IngressValidationError(f"{service} ingress must be non-internal")
        options = ingress.get("Options")
        expected_options = {
            "com.docker.network.bridge.enable_ip_masquerade": "false",
            "com.docker.network.bridge.enable_icc": "false",
        }
        if not isinstance(options, dict) or any(
            options.get(key) != value for key, value in expected_options.items()
        ):
            raise IngressValidationError(f"{service} ingress bridge options are not fail-closed")
        members = ingress.get("Containers")
        if not isinstance(members, dict) or set(members) != {expected_id}:
            raise IngressValidationError(f"{service} ingress must contain exactly its browser service")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--companion-inspect", type=Path, required=True)
    parser.add_argument("--guacamole-inspect", type=Path, required=True)
    parser.add_argument("--companion-ingress-inspect", type=Path, required=True)
    parser.add_argument("--guacamole-ingress-inspect", type=Path, required=True)
    parser.add_argument("--companion-id", required=True)
    parser.add_argument("--guacamole-id", required=True)
    parser.add_argument("--companion-port", type=int, required=True)
    parser.add_argument("--guacamole-port", type=int, required=True)
    args = parser.parse_args()
    try:
        validate(
            _single_record(args.companion_inspect, "companion"),
            _single_record(args.guacamole_inspect, "guacamole"),
            _single_record(args.companion_ingress_inspect, "companion ingress"),
            _single_record(args.guacamole_ingress_inspect, "guacamole ingress"),
            companion_id=args.companion_id,
            guacamole_id=args.guacamole_id,
            companion_port=args.companion_port,
            guacamole_port=args.guacamole_port,
        )
    except IngressValidationError as exc:
        parser.error(str(exc))
    print("RUNTIME_INGRESS_OWNERSHIP=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
