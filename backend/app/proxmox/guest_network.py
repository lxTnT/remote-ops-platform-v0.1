"""Only the configured QEMU management NIC may supply a desktop address."""

from __future__ import annotations

import ipaddress
import json
import re
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import UUID


class AddressError(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


@dataclass(frozen=True)
class GuestAddress:
    uuid: UUID
    mac: str
    ipv4: str


def management_ip(raw: str) -> ipaddress.IPv4Address:
    try:
        ip = ipaddress.IPv4Address(raw)
    except ValueError:
        raise AddressError("ADDRESS_INVALID") from None
    if not any(
        ip in ipaddress.ip_network(cidr)
        for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise AddressError("ADDRESS_INVALID")
    return ip


def subnet(raw: str) -> str:
    return str(ipaddress.ip_network((management_ip(raw), 24), strict=False))


def identity(config: dict[str, Any]) -> tuple[UUID, str]:
    if config.get("template") or config.get("lock"):
        raise AddressError("IDENTITY_CHANGED")
    ids = re.findall(r"(?:^|,)uuid=([a-fA-F0-9-]{36})(?=,|$)", str(config.get("smbios1", "")))
    macs = re.findall(
        r"(?i)(?:^|=)((?:[a-f0-9]{2}:){5}[a-f0-9]{2})(?=,|$)", str(config.get("net0", ""))
    )
    if len(ids) != 1 or len(macs) != 1:
        raise AddressError("IDENTITY_CHANGED")
    try:
        identifier = UUID(ids[0])
    except ValueError:
        raise AddressError("IDENTITY_CHANGED") from None
    mac = macs[0].lower()
    if not identifier.int or mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1:
        raise AddressError("IDENTITY_CHANGED")
    return identifier, mac


def select_ipv4(result: object, mac: str) -> str:
    if not isinstance(result, list) or len(result) > 256:
        raise AddressError("AGENT_UNAVAILABLE")
    nics = [
        nic
        for nic in result
        if isinstance(nic, dict)
        and str(nic.get("hardware-address", "")).lower().replace("-", ":") == mac
    ]
    if not nics:
        raise AddressError("DHCP_PENDING")
    if len(nics) != 1:
        raise AddressError("ADDRESS_CONFLICT")
    ips = nics[0].get("ip-addresses", [])
    if not isinstance(ips, list):
        raise AddressError("ADDRESS_INVALID")
    found = []
    for item in ips:
        if not isinstance(item, dict) or item.get("ip-address-type") != "ipv4":
            continue
        raw = item.get("ip-address")
        if not isinstance(raw, str):
            raise AddressError("ADDRESS_INVALID")
        try:
            ip = ipaddress.IPv4Address(raw)
        except ValueError:
            raise AddressError("ADDRESS_INVALID") from None
        if ip.is_unspecified or ip.is_link_local or ip.is_loopback:
            continue
        prefix = item.get("prefix")
        if type(prefix) is not int or not 1 <= prefix <= 32:
            raise AddressError("ADDRESS_INVALID")
        net = ipaddress.ip_network((ip, prefix), strict=False)
        if prefix < 31 and ip in (net.network_address, net.broadcast_address):
            raise AddressError("ADDRESS_INVALID")
        found.append(str(management_ip(raw)))
    if not found:
        raise AddressError("DHCP_PENDING")
    if len(found) != 1:
        raise AddressError("ADDRESS_CONFLICT")
    return found[0]


def observe(
    fetch: Callable[[str], object], vm_id: int, expected: tuple[UUID, str] | None = None
) -> GuestAddress:
    config = fetch("config?current=1")
    if not isinstance(config, dict):
        raise AddressError("PVE_UNAVAILABLE")
    actual = identity(config)
    if expected is not None and actual != expected:
        raise AddressError("IDENTITY_CHANGED")
    if not re.search(r"(?:^|,)(?:enabled=)?1(?:,|$)", str(config.get("agent", "0"))):
        raise AddressError("AGENT_DISABLED")
    state = fetch("status/current")
    if not isinstance(state, dict) or state.get("vmid") != vm_id or state.get("lock"):
        raise AddressError("IDENTITY_CHANGED")
    if state.get("status") == "stopped" and state.get("qmpstatus", "stopped") == "stopped":
        raise AddressError("VM_OFFLINE")
    if state.get("status") != "running" or state.get("qmpstatus", "running") != "running":
        raise AddressError("PVE_UNAVAILABLE")
    guest = fetch("agent/network-get-interfaces")
    if not isinstance(guest, dict):
        raise AddressError("AGENT_UNAVAILABLE")
    ip = select_ipv4(guest.get("result"), actual[1])
    after = fetch("config?current=1")
    if (
        not isinstance(after, dict)
        or identity(after) != actual
        or config.get("digest") != after.get("digest")
    ):
        raise AddressError("IDENTITY_CHANGED")
    return GuestAddress(*actual, ip)


def lookup(
    settings: Any,
    node: str,
    vm_id: int,
    expected: tuple[UUID, str] | None = None,
    deadline: float | None = None,
) -> GuestAddress:
    from app.proxmox.provider import ProxmoxProviderError, _safe_base_url

    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", node)
        or type(vm_id) is not int
        or not 100 <= vm_id <= 999999999
        or not settings.proxmox_api_token
        or not settings.proxmox_ca_cert_file
    ):
        raise AddressError("PVE_UNAVAILABLE")
    try:
        url = _safe_base_url(settings.proxmox_api_base_url)
        context = ssl.create_default_context(cafile=str(settings.proxmox_ca_cert_file))
        opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))
    except (OSError, ValueError, ProxmoxProviderError):
        raise AddressError("PVE_UNAVAILABLE") from None

    until = min(time.monotonic() + 4, deadline if deadline is not None else float("inf"))

    def fetch(suffix: str) -> object:
        path = f"{url}/nodes/{quote(node, safe='')}/qemu/{vm_id}/{suffix}"
        req = Request(
            path,
            headers={
                "Accept": "application/json",
                "Authorization": "PVEAPIToken=" + settings.proxmox_api_token.get_secret_value(),
            },
        )
        try:
            remaining = until - time.monotonic()
            if remaining <= 0:
                raise AddressError("PVE_UNAVAILABLE")
            with opener.open(req, timeout=remaining) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024 or time.monotonic() >= until:
                    raise ValueError
                return json.loads(raw)["data"]
        except HTTPError as exc:
            exc.close()
            if suffix.startswith("agent/") and exc.code == 500:
                raise AddressError("AGENT_UNAVAILABLE") from None
        except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError):
            pass
        raise AddressError("PVE_UNAVAILABLE")

    return observe(fetch, vm_id, expected)
