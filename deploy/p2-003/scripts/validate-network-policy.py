#!/usr/bin/env python3
"""Check declared managed policy and two samples of local external bridge facts.

Input is a Compose JSON projection containing only network declarations and
service network references. Public output never contains daemon diagnostics or
physical identities. Successful callers may retain the returned samples privately.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

MASQUERADE = "com.docker.network.bridge.enable_ip_masquerade"
ICC = "com.docker.network.bridge.enable_icc"
ALIASES = {
    "app-db",
    "gateway-db",
    "guac-backend",
    "remote-ops-control",
    "guac-extension-control",
    "api-ingress",
    "gateway-ingress",
    "operator-ingress",
    "frontend-ingress",
    "feishu-egress",
    "rdp-egress",
    "proxmox-egress",
}
INPUT_LIMIT = 2 * 1024 * 1024
INSPECT_TIMEOUT = 10


class Rejected(Exception):
    def __init__(self, reason: str, alias: str = ""):
        self.reason = reason
        self.alias = alias if alias in ALIASES else ""
        super().__init__(reason)


def reject(reason: str, alias: str = ""):
    raise Rejected(reason, alias)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            reject("NETWORK_JSON_INVALID")
        result[key] = value
    return result


def parse_json(raw):
    try:
        if len(raw) > INPUT_LIMIT:
            reject("NETWORK_JSON_INVALID")
        return json.loads(
            raw,
            object_pairs_hook=unique_object,
            parse_constant=lambda _: reject("NETWORK_JSON_INVALID"),
        )
    except (ValueError, UnicodeError, RecursionError):
        reject("NETWORK_JSON_INVALID")


def policies(frontend_enabled: bool):
    result = {"guac-extension-control": (True, {})}
    ingress = ["api-ingress", "gateway-ingress", "operator-ingress"]
    if frontend_enabled:
        ingress.append("frontend-ingress")
    for alias in ingress:
        result[alias] = (False, {MASQUERADE: "false", ICC: "false"})
    for alias in ["feishu-egress", "rdp-egress", "proxmox-egress"]:
        result[alias] = (False, {MASQUERADE: "true", ICC: "false"})
    return result


def declarations(config, frontend_enabled):
    if not isinstance(config, dict):
        reject("NETWORK_COMPOSE_INVALID")
    networks, services = config.get("networks"), config.get("services")
    if not isinstance(networks, dict) or not isinstance(services, dict):
        reject("NETWORK_COMPOSE_INVALID")
    referenced = set()
    for service in services.values():
        if not isinstance(service, dict) or not isinstance(
            service.get("networks"), dict
        ):
            reject("NETWORK_COMPOSE_INVALID")
        for alias, attachment in service["networks"].items():
            if alias not in networks or not isinstance(attachment, (dict, type(None))):
                reject("NETWORK_REFERENCE_MISSING", alias)
            referenced.add(alias)
    required = policies(frontend_enabled)
    for alias in required:
        if alias not in referenced:
            reject("NETWORK_REFERENCE_MISSING", alias)
    names = set()
    external = {}
    for alias in sorted(referenced):
        row = networks[alias]
        if not isinstance(row, dict) or type(row.get("external", False)) is not bool:
            reject("NETWORK_COMPOSE_INVALID", alias)
        name = row.get("name")
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,254}", name
        ):
            reject("NETWORK_NAME_INVALID", alias)
        if name in names:
            reject("NETWORK_ROLE_COLLISION", alias)
        names.add(name)
        if row.get("external", False):
            external[alias] = name
        elif alias in required:
            internal = row.get("internal", False)
            if type(internal) is not bool:
                reject("NETWORK_POLICY_INVALID", alias)
            options = row.get("driver_opts", {})
            check_policy(alias, internal, options, required[alias])
    return required, external


def check_policy(alias, internal, options, expected):
    expected_internal, expected_options = expected
    if type(internal) is not bool or internal != expected_internal:
        reject("NETWORK_INTERNAL_MISMATCH", alias)
    if not isinstance(options, dict):
        reject("NETWORK_OPTIONS_INVALID", alias)
    for key, value in expected_options.items():
        if (
            key not in options
            or type(options[key]) is not str
            or options[key] not in {"true", "false"}
        ):
            reject("NETWORK_OPTION_MISSING_OR_INVALID", alias)
        if options[key] != value:
            reject("NETWORK_OPTION_MISMATCH", alias)


def docker_inspect(name):
    try:
        result = subprocess.run(
            ["docker", "network", "inspect", "--", name],
            capture_output=True,
            timeout=INSPECT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        reject("NETWORK_INSPECT_TIMEOUT")
    except OSError:
        reject("NETWORK_INSPECT_FAILED")
    if result.returncode != 0:
        reject("NETWORK_INSPECT_FAILED")
    return parse_json(result.stdout)


def sample(alias, name, required, inspect):
    try:
        rows = inspect(name)
    except Rejected as error:
        raise Rejected(error.reason, alias) from None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        reject("NETWORK_INSPECT_OBJECT_INVALID", alias)
    row = rows[0]
    identity = row.get("Id")
    if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity):
        reject("NETWORK_ID_INVALID", alias)
    if row.get("Name") != name:
        reject("NETWORK_NAME_MISMATCH", alias)
    if row.get("Driver") != "bridge" or row.get("Scope") != "local":
        reject("NETWORK_DRIVER_SCOPE_UNSUPPORTED", alias)
    internal, options = row.get("Internal"), row.get("Options")
    if type(internal) is not bool or not isinstance(options, dict):
        reject("NETWORK_INSPECT_FIELDS_INVALID", alias)
    expected = required.get(alias)
    if expected:
        check_policy(alias, internal, options, expected)
    inspected_options = {
        key: options.get(key) for key in (expected[1] if expected else {})
    }
    return {
        "Id": identity,
        "Name": name,
        "Driver": row["Driver"],
        "Scope": row["Scope"],
        "Internal": internal,
        "Options": inspected_options,
    }


def validate(config, *, frontend_enabled, inspect=docker_inspect):
    required, external = declarations(config, frontend_enabled)
    samples = []
    for _ in range(2):
        snapshot = {}
        physical_ids = set()
        for alias, name in external.items():
            item = sample(alias, name, required, inspect)
            if item["Id"] in physical_ids:
                reject("NETWORK_ROLE_COLLISION", alias)
            physical_ids.add(item["Id"])
            snapshot[alias] = item
        samples.append(snapshot)
    if samples[0] != samples[1]:
        reject("NETWORK_SAMPLE_CHANGED")
    return {
        "external_count": len(external),
        "policy_count": len(required),
        "samples": samples,
    }


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        if args not in [["0"], ["1"]]:
            reject("NETWORK_REQUEST_INVALID")
        result = validate(
            parse_json(sys.stdin.buffer.read(INPUT_LIMIT + 1)),
            frontend_enabled=args == ["1"],
        )
        print(
            f"NETWORK_PREFLIGHT=PASS EXTERNAL={result['external_count']} POLICIES={result['policy_count']} SAMPLES=2"
        )
        return 0
    except Rejected as error:
        alias = f" NETWORK={error.alias}" if error.alias else ""
        print(f"NETWORK_PREFLIGHT=FAIL REASON={error.reason}{alias}")
        return 1
    except Exception:
        print("NETWORK_PREFLIGHT=FAIL REASON=NETWORK_INPUT_INVALID")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
