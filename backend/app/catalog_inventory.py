"""Fail-closed, value-free inventory for the company Guacamole catalog.

The runtime still owns the exact catalog bytes and digest. This module only
parses structure so readiness and administration can prove that every
connection ID is known and complete without returning credential values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


class CatalogError(ValueError):
    """A fixed reason only; never render catalog values."""

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
_REQUIRED = {
    "protocol",
    "parameter.hostname",
    "parameter.port",
    "parameter.username",
    "parameter.password",
    "parameter.security",
}
_OPTIONAL = {"parameter.domain", "parameter.ignore-cert"}


@dataclass(frozen=True)
class CatalogRecord:
    connection_id: str
    protocol: str
    keys: frozenset[str]
    ignore_certificate: bool
    nla: bool = False


@dataclass(frozen=True)
class CatalogInventory:
    records: dict[str, CatalogRecord]

    @property
    def connection_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self.records))


def _parse_entries(raw: bytes) -> dict[str, str]:
    entries: dict[str, str] = {}
    for raw_line in raw.decode("iso-8859-1").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        if "=" not in line:
            raise CatalogError("CATALOG_FORMAT_INVALID")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in entries:
            raise CatalogError("CATALOG_DUPLICATE")
        entries[key] = value.strip()
    return entries


def load_catalog_inventory(path: Path) -> CatalogInventory:
    return parse_catalog_inventory(path.read_bytes())


def parse_catalog_inventory(raw: bytes) -> CatalogInventory:
    entries = _parse_entries(raw)
    grouped: dict[str, dict[str, str]] = {}
    for key, value in entries.items():
        if not key.startswith("connection."):
            raise CatalogError("CATALOG_CONNECTION_KEY_INVALID")
        remainder = key[len("connection.") :]
        parameter_marker = ".parameter."
        if parameter_marker in remainder:
            connection_id, suffix = remainder.split(parameter_marker, 1)
            property_name = f"parameter.{suffix}"
        elif remainder.endswith(".protocol"):
            connection_id = remainder[: -len(".protocol")]
            property_name = "protocol"
        else:
            raise CatalogError("CATALOG_CONNECTION_KEY_INVALID")
        if not _SAFE_ID.fullmatch(connection_id):
            raise CatalogError("CATALOG_CONNECTION_KEY_INVALID")
        grouped.setdefault(connection_id, {})[property_name] = value
    if not grouped:
        raise CatalogError("CATALOG_MAPPING_MISSING")
    records: dict[str, CatalogRecord] = {}
    for connection_id, values in grouped.items():
        if set(values) - (_REQUIRED | _OPTIONAL):
            raise CatalogError("CATALOG_MAPPING_NOT_EXACT")
        if values.get("protocol") != "rdp":
            raise CatalogError("CATALOG_PROTOCOL_INVALID")
        if not _REQUIRED.issubset(values):
            raise CatalogError("CATALOG_RDP_PARAMETER_MISSING")
        if any(not values[key] for key in _REQUIRED):
            raise CatalogError("CATALOG_RDP_PARAMETER_MISSING")
        if "parameter.domain" in values and not values["parameter.domain"]:
            raise CatalogError("CATALOG_RDP_PARAMETER_MISSING")
        if "parameter.ignore-cert" in values and values["parameter.ignore-cert"] != "true":
            raise CatalogError("CATALOG_IGNORE_CERT_VALUE_INVALID")
        try:
            port = int(values["parameter.port"])
        except ValueError as exc:
            raise CatalogError("CATALOG_RDP_PORT_INVALID") from exc
        if not 1 <= port <= 65535:
            raise CatalogError("CATALOG_RDP_PORT_INVALID")
        records[connection_id] = CatalogRecord(
            connection_id=connection_id,
            protocol="rdp",
            keys=frozenset(values),
            ignore_certificate=values.get("parameter.ignore-cert") == "true",
            nla=values.get("parameter.security") == "nla",
        )
    return CatalogInventory(records=records)


def validate_catalog_bindings(
    inventory: CatalogInventory, *, expected_connection_ids: set[str],
    declared_connection_ids: set[str] | None = None,
) -> None:
    actual = set(inventory.connection_ids)
    if actual != expected_connection_ids | (declared_connection_ids or set()):
        raise CatalogError("CATALOG_ORPHAN_CONNECTION")


__all__ = [
    "CatalogInventory",
    "CatalogRecord",
    "load_catalog_inventory",
    "parse_catalog_inventory",
    "validate_catalog_bindings",
]
