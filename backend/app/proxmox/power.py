"""Dedicated allowlisted PVE power client. Only the private power worker loads this module."""

import hashlib
import ipaddress
import json
import re
import socket
import ssl
import struct
from pathlib import Path
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.db.models import ProxmoxStatus, utcnow
from app.proxmox.provider import ProxmoxVmSnapshot

Action = Literal["START", "SHUTDOWN"]
MAX_REPLY = 128 * 1024


class PowerError(Exception):
    """Finite, non-sensitive reason suitable for operator audit."""


class PowerRejected(PowerError):
    """PVE rejected the request before creating a task."""


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    instance_id: UUID
    node: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]{0,126}$")
    vm_id: int = Field(ge=1, le=999_999_999, strict=True)
    vm_uuid: UUID
    connection_id: str = Field(min_length=1, max_length=255)
    rdp_host: str
    rdp_port: int = Field(default=3389, ge=1, le=65535, strict=True)

    @field_validator("rdp_host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            if not re.fullmatch(r"(?=.{1,253}$)(?:[A-Za-z0-9-]+\.)*[A-Za-z0-9-]+", value):
                raise ValueError("Invalid RDP host") from None
            return value


class PowerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    base_url: str
    token_file: Path
    ca_file: Path
    min_free_memory_mib: int = Field(default=1024, ge=1, strict=True)
    targets: list[Target] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def check_scope(self) -> "PowerConfig":
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path.rstrip("/") != "/api2/json"
            or not self.token_file.is_absolute()
            or not self.ca_file.is_absolute()
            or len({x.instance_id for x in self.targets}) != len(self.targets)
            or len({x.vm_id for x in self.targets}) != len(self.targets)
            or len({x.vm_uuid for x in self.targets}) != len(self.targets)
            or len({x.connection_id for x in self.targets}) != len(self.targets)
        ):
            raise ValueError("Invalid PVE power worker scope")
        return self

    def target_digest(self, target: Target) -> str:
        data = [self.base_url.rstrip("/"), target.model_dump(mode="json")]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def check_upid(upid: str, target: Target, action: Action, identity: str) -> bool:
    # Validate all components before accepting even a PVE-provided or operator-supplied handle.
    if not isinstance(upid, str) or not (0 < len(upid) <= 255):
        return False
    fields = upid.split(":")
    task = "qmstart" if action == "START" else "qmshutdown"
    return (
        len(fields) == 9
        and fields[:2] == ["UPID", target.node]
        and fields[-1] == ""
        and all(re.fullmatch(r"[A-Fa-f0-9]{8,16}", field) for field in fields[2:5])
        and fields[5:8] == [task, str(target.vm_id), identity]
    )


class PowerProvider:
    def __init__(self, config: PowerConfig):
        self.config = config
        token = config.token_file.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[^\s:=!]+@[^\s:=!]+![^\s:=!]+=[^\s]+", token):
            raise PowerError("POWER_TOKEN_INVALID")
        self.identity = token.split("=", 1)[0]
        self._auth = "PVEAPIToken=" + token
        self._opener = build_opener(
            ProxyHandler({}),
            _NoRedirect(),
            HTTPSHandler(context=ssl.create_default_context(cafile=config.ca_file)),
        )
        self._targets = {item.instance_id: item for item in config.targets}

    def _call(self, target: Target, path: str, body: bytes | None = None) -> object:
        if self._targets.get(target.instance_id) != target:
            raise PowerError("POWER_TARGET_NOT_ALLOWED")
        request = Request(
            self.config.base_url.rstrip("/") + "/nodes/" + quote(target.node, safe="") + "/" + path,
            data=body,
            method="POST" if body is not None else "GET",
            headers={"Accept": "application/json", "Authorization": self._auth},
        )
        try:
            with self._opener.open(request, timeout=5) as response:
                raw = response.read(MAX_REPLY + 1)
            if len(raw) > MAX_REPLY:
                raise PowerError("POWER_RESPONSE_INVALID")
            return json.loads(raw)["data"]
        except HTTPError as error:
            if error.code in (401, 403):
                raise PowerRejected("POWER_FORBIDDEN") from None
            raise PowerError("POWER_HTTP_ERROR") from None
        except (URLError, OSError, ValueError, KeyError, TypeError):
            raise PowerError("POWER_RESPONSE_UNCONFIRMED") from None

    def state(self, target: Target) -> ProxmoxVmSnapshot:
        conf = self._call(target, f"qemu/{target.vm_id}/config")
        if (
            not isinstance(conf, dict)
            or conf.get("lock")
            or conf.get("template") not in (None, 0, "0")
        ):
            raise PowerError("POWER_VM_LOCKED")
        match = re.search(r"(?:^|,)uuid=([a-fA-F0-9-]{36})(?:,|$)", str(conf.get("smbios1", "")))
        if not match or str(target.vm_uuid) != match[1].lower():
            raise PowerError("POWER_TARGET_MISMATCH")
        data = self._call(target, f"qemu/{target.vm_id}/status/current")
        if not isinstance(data, dict) or data.get("vmid") != target.vm_id or data.get("lock"):
            raise PowerError("POWER_TARGET_MISMATCH")
        if isinstance(data.get("ha"), dict) and data["ha"].get("managed") not in (None, 0, "0"):
            raise PowerError("POWER_VM_HA_MANAGED")
        power = data.get("status")
        if power not in ("running", "stopped") or (
            power == "running" and data.get("qmpstatus", "running") != "running"
        ):
            raise PowerError("POWER_VM_STATE_UNKNOWN")
        return ProxmoxVmSnapshot(
            target.node,
            target.vm_id,
            str(data.get("name", "")),
            ProxmoxStatus(power.upper()),
            data.get("uptime"),
            data.get("cpu"),
            data.get("mem"),
            data.get("maxmem"),
            utcnow(),
        )

    def can_start(self, target: Target, snapshot: ProxmoxVmSnapshot) -> bool:
        node = self._call(target, "status")
        memory = node.get("memory", {}) if isinstance(node, dict) else {}
        free = memory.get("free")
        required = snapshot.memory_max_bytes
        if type(free) is not int or type(required) is not int or required <= 0:
            raise PowerError("POWER_CAPACITY_UNKNOWN")
        return free >= required + self.config.min_free_memory_mib * 1024**2

    def submit(self, target: Target, action: Action) -> str:
        if action not in ("START", "SHUTDOWN"):
            raise PowerError("POWER_INVALID_ACTION")
        path = f"qemu/{target.vm_id}/status/" + ("start" if action == "START" else "shutdown")
        result = self._call(target, path, b"" if action == "START" else b"forceStop=0&timeout=120")
        if not isinstance(result, str) or not check_upid(result, target, action, self.identity):
            raise PowerError("POWER_TASK_ID_UNCONFIRMED")
        return result

    def task_state(
        self, target: Target, action: Action, upid: str
    ) -> Literal["running", "ok", "failed"]:
        if not check_upid(upid, target, action, self.identity):
            raise PowerError("POWER_TASK_ID_UNCONFIRMED")
        status = self._call(target, "tasks/" + quote(upid, safe="") + "/status")
        if not isinstance(status, dict) or status.get("upid") != upid:
            raise PowerError("POWER_TASK_ID_UNCONFIRMED")
        if status.get("status") == "running":
            return "running"
        if status.get("status") != "stopped" or not status.get("exitstatus"):
            raise PowerError("POWER_TASK_UNCONFIRMED")
        return "ok" if status["exitstatus"] == "OK" else "failed"

    def rdp_ready(self, target: Target) -> bool:
        """Check the X.224 response and RDP security negotiation without logging in."""
        if self._targets.get(target.instance_id) != target:
            return False
        request = bytes.fromhex("030000130ee00000000000010008000b000000")
        try:
            with socket.create_connection((target.rdp_host, target.rdp_port), timeout=2) as sock:
                sock.sendall(request)
                with sock.makefile("rb") as response:
                    header = response.read(4)
                    if len(header) != 4 or header[:2] != b"\x03\x00":
                        return False
                    size = int.from_bytes(header[2:], "big")
                    if size != 19:
                        return False
                    packet = response.read(size - 4)
                    return (
                        len(packet) == 15
                        and packet[:2] == b"\x0e\xd0"
                        and packet[7] == 2
                        and packet[9:11] == b"\x08\x00"
                        and struct.unpack("<I", packet[11:15])[0] in (1, 2, 8)
                    )
        except OSError:
            return False
