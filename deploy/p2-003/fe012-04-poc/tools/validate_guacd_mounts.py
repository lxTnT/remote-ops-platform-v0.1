#!/usr/bin/env python3
"""Validate the running guacd mount and hardening boundary.

The runtime smoke gate passes one ``docker inspect`` record to this validator.
Only the exact temporary HOME mount is allowed to make FreeRDP state writable;
the root filesystem, capabilities, privilege boundary, and transfer bind must
remain constrained.  Error messages intentionally contain no inspect payload.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


class GuacdMountValidationError(ValueError):
    """Raised when the running guacd security/mount contract is not exact."""


def _single_record(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GuacdMountValidationError(
            "guacd inspect is unavailable or invalid"
        ) from exc
    if not isinstance(payload, list) or len(payload) != 1 or not isinstance(payload[0], dict):
        raise GuacdMountValidationError(
            "guacd inspect must contain exactly one record"
        )
    return payload[0]


def _require_exact_set(actual: Any, expected: set[str], label: str) -> None:
    if (
        not isinstance(actual, list)
        or any(not isinstance(item, str) for item in actual)
        or set(actual) != expected
        or len(actual) != len(expected)
    ):
        raise GuacdMountValidationError(f"guacd {label} hardening is not exact")


def validate(record: dict[str, Any]) -> None:
    """Require exact guacd mounts and the unchanged container hardening."""

    state = record.get("State")
    if not isinstance(state, dict) or state.get("Running") is not True:
        raise GuacdMountValidationError("guacd container is not running")

    host_config = record.get("HostConfig")
    if not isinstance(host_config, dict):
        raise GuacdMountValidationError("guacd HostConfig is missing")
    if host_config.get("ReadonlyRootfs") is not True:
        raise GuacdMountValidationError("guacd root filesystem is not read-only")
    _require_exact_set(host_config.get("CapDrop"), {"ALL"}, "cap_drop")
    _require_exact_set(
        host_config.get("SecurityOpt"), {"no-new-privileges:true"}, "no-new-privileges"
    )

    mounts = record.get("Mounts")
    if not isinstance(mounts, list) or len(mounts) != 3:
        raise GuacdMountValidationError(
            "guacd must expose exactly /tmp, /home/guacd, and /transfer mounts"
        )
    by_destination: dict[str, dict[str, Any]] = {}
    for mount in mounts:
        if not isinstance(mount, dict):
            raise GuacdMountValidationError("guacd mount record is invalid")
        destination = mount.get("Destination")
        if not isinstance(destination, str) or destination in by_destination:
            raise GuacdMountValidationError("guacd mount destinations are not unique")
        by_destination[destination] = mount
    if set(by_destination) != {"/tmp", "/home/guacd", "/transfer"}:
        raise GuacdMountValidationError(
            "guacd mount destinations are not the exact constrained set"
        )

    for destination in ("/tmp", "/home/guacd"):
        mount = by_destination[destination]
        if mount.get("Type") != "tmpfs" or mount.get("RW") is not True:
            raise GuacdMountValidationError(
                f"guacd {destination} must be a writable tmpfs"
            )
        if mount.get("Source") not in ("", "tmpfs"):
            raise GuacdMountValidationError(
                f"guacd {destination} must not use a host source"
            )

    transfer = by_destination["/transfer"]
    if transfer.get("Type") != "bind" or transfer.get("RW") is not True:
        raise GuacdMountValidationError(
            "guacd /transfer must remain a writable controlled bind"
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inspect", type=Path, required=True)
    args = parser.parse_args()
    try:
        validate(_single_record(args.inspect))
    except GuacdMountValidationError as exc:
        print(f"RESULT: FAIL\nREASON: {exc}", file=sys.stderr)
        return 1
    print("GUACD_HOME_MOUNTS=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
