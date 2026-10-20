"""Strict non-secret C2 declaration shared by the API and host producer.

Only standard-library imports: the packaged host helper uses the same parser.
No catalog values, credential digest, URL or connection parameters belong here.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

MAX_PROJECTION_BYTES = 64 * 1024
MAX_OPTIONS = 128
SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,255}\Z")
NODE = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")
POLICIES = {"STRICT", "TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"}


class SourceError(ValueError):
    def __init__(self, code: str = "CATALOG_OPTION_SOURCE_UNAVAILABLE"):
        super().__init__(code)
        self.code = code


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SourceError()
        result[key] = value
    return result


def strict_json(raw: str | bytes, *, maximum: int = MAX_PROJECTION_BYTES) -> Any:
    if len(raw.encode("utf-8") if isinstance(raw, str) else raw) > maximum:
        raise SourceError()
    try:
        return json.loads(
            raw,
            object_pairs_hook=unique_object,
            parse_constant=lambda _: (_ for _ in ()).throw(SourceError()),
        )
    except (ValueError, TypeError, UnicodeError):
        raise SourceError() from None


def declarations(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_OPTIONS:
        raise SourceError()
    seen_vm, seen_cid = set(), set()
    result = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {
            "provider",
            "proxmox_node",
            "proxmox_vm_id",
            "connection_id",
            "certificate_policy",
        }:
            raise SourceError()
        node, vmid, cid = entry["proxmox_node"], entry["proxmox_vm_id"], entry["connection_id"]
        if (
            entry["provider"] != "primary"
            or not isinstance(node, str)
            or not NODE.fullmatch(node)
            or node in {".", ".."}
            or type(vmid) is not int
            or not 0 <= vmid <= 2**31 - 1
            or not isinstance(cid, str)
            or not SAFE_ID.fullmatch(cid)
            or not isinstance(entry["certificate_policy"], str)
            or entry["certificate_policy"] not in POLICIES
            or (node, vmid) in seen_vm
            or cid in seen_cid
        ):
            raise SourceError()
        seen_vm.add((node, vmid))
        seen_cid.add(cid)
        result.append(dict(entry))
    return sorted(result, key=lambda x: (x["proxmox_node"], x["proxmox_vm_id"], x["connection_id"]))


@dataclass(frozen=True)
class RegistrationSource:
    state: str
    marker: str
    declared: tuple[dict[str, Any], ...]

    @property
    def connection_ids(self) -> set[str]:
        return {item["connection_id"] for item in self.declared}

    def permits(self, node: str, vmid: int, connection_id: str) -> bool:
        return any(
            x["proxmox_node"] == node
            and x["proxmox_vm_id"] == vmid
            and x["connection_id"] == connection_id
            for x in self.declared
        )

    def option(self, item: dict[str, Any]) -> dict[str, str]:
        return {
            "connection_id": item["connection_id"],
            "display_label": item["connection_id"],
            "protocol": "rdp",
            "compatibility_marker": item["certificate_policy"],
            "source_version_marker": self.marker,
        }

    def mapping(self) -> dict[str, Any]:
        return {
            "version": 1,
            "state": self.state,
            "source_version_marker": self.marker,
            "declarations": list(self.declared),
        }


def parse_source(value: object) -> RegistrationSource:
    if isinstance(value, (bytes, str)):
        value = strict_json(value)
    if not isinstance(value, dict) or set(value) != {
        "version",
        "state",
        "source_version_marker",
        "declarations",
    }:
        raise SourceError()
    if (
        type(value["version"]) is not int
        or value["version"] != 1
        or not isinstance(value["state"], str)
        or value["state"] not in {"STAGED", "ACTIVE"}
    ):
        raise SourceError()
    marker = value["source_version_marker"]
    try:
        if not isinstance(marker, str) or str(UUID(marker)) != marker:
            raise SourceError()
    except (ValueError, AttributeError):
        raise SourceError() from None
    result = RegistrationSource(value["state"], marker, tuple(declarations(value["declarations"])))
    if len(canonical(result.mapping())) > MAX_PROJECTION_BYTES:
        raise SourceError()
    return result


def active_source(raw: str | None, enabled: bool) -> RegistrationSource:
    if not raw:
        raise SourceError()
    source = parse_source(raw)
    if not enabled or source.state != "ACTIVE":
        raise SourceError()
    return source


def selection_marker(node: str, vmid: int, name: str, status: str) -> str:
    return hashlib.sha256(
        canonical(
            {"provider": "primary", "node": node, "vm_id": vmid, "name": name, "status": status}
        )
    ).hexdigest()


def configuration_identity(source_marker: str | None, company_policy_enabled: bool) -> str | None:
    """Hash only the non-secret source/policy inputs shared with the host.

    The identity lets the API reject a host capability projection produced
    from a different current source or site policy without exposing config
    values.  ``None`` is used while no active source is configured.
    """

    if type(company_policy_enabled) is not bool:
        raise SourceError("CATALOG_OPTION_SOURCE_UNAVAILABLE")
    if source_marker is None:
        return None
    try:
        if not isinstance(source_marker, str) or str(UUID(source_marker)) != source_marker:
            raise SourceError("CATALOG_OPTION_SOURCE_UNAVAILABLE")
    except (ValueError, AttributeError):
        raise SourceError("CATALOG_OPTION_SOURCE_UNAVAILABLE") from None
    return hashlib.sha256(
        canonical(
            {
                "source_version_marker": source_marker,
                "company_test_rdp_certificate_exception_enabled": bool(
                    company_policy_enabled
                ),
            }
        )
    ).hexdigest()
