"""Dedicated allowlisted PVE power client. Only the private power worker loads this module."""

import hashlib
import ipaddress
import json
import re
import socket
import ssl
import struct
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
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


class RegisteredTarget(Target):
    """An admin-verified identity, never a source of an RDP hostname or snapshot scope."""

    mac: str = Field(pattern=r"^(?:[a-f0-9]{2}:){5}[a-f0-9]{2}$")
    rdp_host: str = "unresolved.invalid"


class PowerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    base_url: str
    token_file: Path
    ca_file: Path
    min_free_memory_mib: int = Field(default=1024, ge=1, strict=True)
    dynamic_rdp: bool = Field(default=False, strict=True)
    registration_digests: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = Field(
        default_factory=list, max_length=1024
    )
    targets: list[Target] = Field(min_length=1, max_length=256)
    rdp_endpoints: dict[
        UUID, tuple[str, Annotated[int, Field(ge=1, le=65535, strict=True)]]
    ] | None = None
    snapshot_vm_ids: list[Annotated[int, Field(strict=True, ge=1, le=999_999_999)]] = Field(
        default_factory=list, max_length=256
    )
    snapshot_min_free_mib: int = Field(default=1024, ge=1, strict=True)

    @model_validator(mode="after")
    def check_scope(self) -> "PowerConfig":
        if self.rdp_endpoints is not None:
            if not self.rdp_endpoints.keys() <= {target.instance_id for target in self.targets}:
                raise ValueError("Unrecognized RDP target")
            for host, _ in self.rdp_endpoints.values():
                Target.validate_host(host)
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
            or len(self.snapshot_vm_ids) != len(set(self.snapshot_vm_ids))
            or not set(self.snapshot_vm_ids).issubset({x.vm_id for x in self.targets})
            or (self.registration_digests and not self.dynamic_rdp)
            or len(self.registration_digests) != len(set(self.registration_digests))
        ):
            raise ValueError("Invalid PVE power worker scope")
        return self

    def target_digest(self, target: Target) -> str:
        data = [self.base_url.rstrip("/"), target.model_dump(mode="json")]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def endpoint_digest(self, target: Target) -> str:
        if not isinstance(target, RegisteredTarget):
            return self.target_digest(target)
        data = ["registered-power-v1", self.base_url.rstrip("/"), target.node,
                target.vm_id, target.connection_id]
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


@contextmanager
def _pin_registration(digest: str) -> Iterator[None]:
    """Keep the registered host projection pinned across a single power POST."""
    try:
        family = getattr(socket, "AF_UNIX", None)
        if family is None:
            raise PowerRejected("POWER_REGISTRATION_UNAVAILABLE")
        client = socket.socket(family, socket.SOCK_STREAM)
    except (AttributeError, OSError):
        raise PowerRejected("POWER_REGISTRATION_UNAVAILABLE") from None
    with client:
        try:
            client.settimeout(6)
            client.connect("/run/remote-ops/snapshot-admission.sock")
            client.sendall((digest + "+").encode("ascii"))
            if client.recv(1) != b"1":
                raise PowerRejected("POWER_REGISTRATION_UNAVAILABLE")
        except OSError:
            raise PowerRejected("POWER_REGISTRATION_UNAVAILABLE") from None
        yield


def _current_rdp_endpoint(target_digest: str) -> tuple[str, int] | None:
    try:
        family = getattr(socket, "AF_UNIX", None)
        if family is None:
            return None
        with socket.socket(family, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect("/run/remote-ops/snapshot-admission.sock")
            client.sendall((target_digest + "?").encode("ascii"))
            with client.makefile("rb") as stream:
                payload = stream.readline(512)
        if not payload.endswith(b"\n"):
            return None
        result = json.loads(payload)
        if not isinstance(result, list) or len(result) != 2:
            return None
        host, port = result
        if not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535:
            return None
        return Target.validate_host(host), port
    except (OSError, ValueError, AttributeError):
        return None


def check_upid(upid: str, target: Target, action: Action, identity: str) -> bool:
    return check_task_upid(upid, target, "qmstart" if action == "START" else "qmshutdown", identity)


def check_task_upid(upid: str, target: Target, task: str, identity: str) -> bool:
    # Validate all components before accepting even a PVE-provided or operator-supplied handle.
    if not isinstance(upid, str) or not (0 < len(upid) <= 255):
        return False
    fields = upid.split(":")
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

    def refresh_registrations(self, candidates: list[RegisteredTarget]) -> None:
        """Replace the supplemental view atomically; pinned (including snapshot) scope is fixed."""
        approved = set(self.config.registration_digests)
        pinned = self.config.targets
        allowed = [
            entry for entry in candidates
            if self.config.endpoint_digest(entry) in approved
            and entry.vm_uuid.int
            and not any(
                entry.instance_id == item.instance_id or entry.vm_id == item.vm_id
                or entry.connection_id == item.connection_id or entry.vm_uuid == item.vm_uuid
                for item in pinned
            )
        ]
        selected = {item.instance_id: item for item in pinned}
        for target in allowed:
            if any(
                target is not other and (
                    target.vm_id == other.vm_id or target.instance_id == other.instance_id
                    or target.vm_uuid == other.vm_uuid
                    or target.connection_id == other.connection_id
                    or target.mac == other.mac
                ) for other in allowed
            ):
                continue
            selected[target.instance_id] = target
        self._targets = selected

    def live_targets(self) -> tuple[Target, ...]:
        return tuple(self._targets.values())

    def _call(
        self, target: Target, path: str, body: bytes | None = None, *, envelope: bool = False
    ) -> object:
        if self._targets.get(target.instance_id) != target:
            raise PowerError("POWER_TARGET_NOT_ALLOWED")
        return self._request("/nodes/" + quote(target.node, safe="") + "/" + path, body, envelope)

    def check_capability(self, target: Target) -> None:
        if self._targets.get(target.instance_id) != target:
            raise PowerError("POWER_TARGET_NOT_ALLOWED")
        for path, required in (
            (f"/vms/{target.vm_id}", {"VM.Audit", "VM.PowerMgmt"}),
            (f"/nodes/{target.node}", {"Sys.Audit"}),
        ):
            permissions = self._request("/access/permissions?" + urlencode({"path": path}))
            rights = permissions.get(path) if isinstance(permissions, dict) else None
            # The PVE value represents ACL propagation. Non-propagating rights are valid.
            if not isinstance(rights, dict) or not required.issubset(rights):
                raise PowerError("POWER_TARGET_NOT_AUTHORIZED")
        self.state(target)  # includes the configured guest UUID and HA eligibility

    def _request(self, path: str, body: bytes | None = None, envelope: bool = False) -> object:
        request = Request(
            self.config.base_url.rstrip("/") + path,
            data=body,
            method="POST" if body is not None else "GET",
            headers={"Accept": "application/json", "Authorization": self._auth},
        )
        try:
            with self._opener.open(request, timeout=5) as response:
                raw = response.read(MAX_REPLY + 1)
            if len(raw) > MAX_REPLY:
                raise PowerError("POWER_RESPONSE_INVALID")
            reply = json.loads(raw)
            return reply if envelope else reply["data"]
        except HTTPError as error:
            if error.code in (401, 403):
                raise PowerRejected("POWER_FORBIDDEN") from None
            raise PowerError("POWER_HTTP_ERROR") from None
        except (URLError, OSError, ValueError, KeyError, TypeError):
            raise PowerError("POWER_RESPONSE_UNCONFIRMED") from None

    def _task_window(
        self, target: Target, query: dict[str, str | int], deadline: float
    ) -> dict[str, dict[str, Any]]:
        """Read a bounded complete window. PVE omits total for zero matching rows."""
        rows: dict[str, dict[str, Any]] = {}
        total = None
        page_size = 64
        while time.monotonic() < deadline:
            params = urlencode({**query, "start": len(rows), "limit": page_size})
            result = self._call(target, "tasks?" + params, envelope=True)
            if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                break
            items = result["data"]
            count = result.get("total", 0 if not items else None)
            if (
                type(count) is not int
                or not 0 <= count <= 512
                or (total is not None and count != total)
                or len(items) != min(page_size, count - len(rows))
            ):
                break
            total = count
            for item in items:
                if not isinstance(item, dict) or item.get("node") != target.node:
                    raise PowerError("POWER_TASK_HISTORY_UNCONFIRMED")
                upid = item.get("upid")
                if not isinstance(upid, str):
                    raise PowerError("POWER_TASK_HISTORY_UNCONFIRMED")
                parts = upid.split(":")
                if (
                    len(parts) != 9
                    or parts[:2] != ["UPID", target.node]
                    or parts[-1] != ""
                    or not all(re.fullmatch("[a-fA-F0-9]{8,16}", field) for field in parts[2:5])
                    or not parts[5]
                    or parts[5] != item.get("type")
                    or not parts[7]
                    or parts[6] != str(item.get("id") or "")
                    or int(parts[4], 16) != item.get("starttime")
                    or upid in rows
                ):
                    raise PowerError("POWER_TASK_HISTORY_UNCONFIRMED")
                rows[upid] = item
            if len(rows) == total:
                if time.monotonic() > deadline:
                    break
                return rows
        raise PowerError("POWER_TASK_HISTORY_UNCONFIRMED")

    @staticmethod
    def _can_affect(item: dict[str, Any], target: Target) -> bool:
        identifier = str(item.get("id") or "")
        if identifier.isdecimal():
            return int(identifier) == target.vm_id
        # Node-wide or ambiguous IDs can include bulk shutdown, migration and backup.
        # A node console without a guest ID is a terminal channel, not a VM console task.
        if item["type"] == "vncshell" and item.get("id") in (None, ""):
            return False
        return str(item["type"]) != "aptupdate"

    def verify_task_history(
        self, target: Target, parked_upid: str | None, *,
        verified_snapshot_tasks: frozenset[str] = frozenset(),
        recovery_start: str | None = None,
    ) -> None:
        # PVE's task list silently limits non-auditors to their own tasks. The node
        # status endpoint requires Sys.Audit on precisely this node for this token.
        status = self._call(target, "status")
        if not isinstance(status, dict) or not isinstance(status.get("memory"), dict):
            raise PowerError("POWER_TASK_HISTORY_UNCONFIRMED")
        deadline = time.monotonic() + 12
        if recovery_start is not None:
            if parked_upid is not None or verified_snapshot_tasks:
                raise PowerError("POWER_RECOVERY_PROVENANCE_LOST")
            parked_upid = recovery_start
        if parked_upid is not None:
            expected_action: Action = "START" if recovery_start is not None else "SHUTDOWN"
            if not check_upid(parked_upid, target, expected_action, self.identity):
                raise PowerError("POWER_PARK_PROVENANCE_LOST")
            since = int(parked_upid.split(":")[4], 16)
            query: dict[str, str | int] = {"source": "all", "since": since}
            targeted = self._task_window(target, {**query, "vmid": target.vm_id}, deadline)
            expected_tasks = {parked_upid, *verified_snapshot_tasks}
            if set(targeted) != expected_tasks:
                raise PowerError("POWER_PARK_PROVENANCE_LOST")
            anchor = targeted[parked_upid]
            if (
                anchor.get("status") != "OK"
                or type(anchor.get("endtime")) is not int
                or anchor["endtime"] < since
            ):
                raise PowerError("POWER_PARK_PROVENANCE_LOST")
            for upid in verified_snapshot_tasks:
                item = targeted[upid]
                if (
                    item["type"] not in {"qmsnapshot", "qmrollback"}
                    or not check_task_upid(upid, target, item["type"], self.identity)
                    or item.get("status") != "OK"
                    or type(item.get("endtime")) is not int
                    or not anchor["endtime"] <= item["starttime"] <= item["endtime"]
                ):
                    raise PowerError("POWER_PARK_PROVENANCE_LOST")
            history = self._task_window(target, query, deadline)
            if not expected_tasks.issubset(history) or any(
                self._can_affect(item, target)
                for upid, item in history.items()
                if upid not in expected_tasks
            ):
                raise PowerError("POWER_PARK_PROVENANCE_LOST")
        active = self._task_window(target, {"source": "active"}, deadline)
        for item in active.values():
            status = item.get("status")
            if self._can_affect(item, target) and (
                not isinstance(status, str)
                or status.upper() in {"", "RUNNING", "UNKNOWN"}
                or type(item.get("endtime")) is not int
                or item["endtime"] < item["starttime"]
            ):
                raise PowerError("POWER_EXTERNAL_TASK_ACTIVE")

    def state(self, target: Target) -> ProxmoxVmSnapshot:
        query = "?current=1" if isinstance(target, RegisteredTarget) else ""
        conf = self._call(target, f"qemu/{target.vm_id}/config{query}")
        if (
            not isinstance(conf, dict)
            or conf.get("lock")
            or conf.get("template") not in (None, 0, "0")
        ):
            raise PowerError("POWER_VM_LOCKED")
        match = re.search(r"(?:^|,)uuid=([a-fA-F0-9-]{36})(?:,|$)", str(conf.get("smbios1", "")))
        if not match or str(target.vm_uuid) != match[1].lower():
            raise PowerError("POWER_TARGET_MISMATCH")
        if isinstance(target, RegisteredTarget):
            from app.proxmox.guest_network import AddressError, identity

            try:
                if identity(conf) != (target.vm_uuid, target.mac):
                    raise PowerError("POWER_TARGET_MISMATCH")
            except AddressError:
                raise PowerError("POWER_TARGET_MISMATCH") from None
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
        free = memory.get("available", memory.get("free"))
        required = snapshot.memory_max_bytes
        if type(free) is not int or type(required) is not int or required <= 0:
            raise PowerError("POWER_CAPACITY_UNKNOWN")
        return free >= required + self.config.min_free_memory_mib * 1024**2

    def submit(self, target: Target, action: Action) -> str:
        if action not in ("START", "SHUTDOWN"):
            raise PowerError("POWER_INVALID_ACTION")
        path = f"qemu/{target.vm_id}/status/" + ("start" if action == "START" else "shutdown")
        body = b"" if action == "START" else b"forceStop=0&timeout=120"
        if isinstance(target, RegisteredTarget):
            with _pin_registration(self.config.endpoint_digest(target)):
                result = self._call(target, path, body)
        else:
            result = self._call(target, path, body)
        if not isinstance(result, str) or not check_upid(result, target, action, self.identity):
            raise PowerError("POWER_TASK_ID_UNCONFIRMED")
        return result

    def task_state(
        self, target: Target, action: Action, upid: str
    ) -> Literal["running", "ok", "failed"]:
        if not check_upid(upid, target, action, self.identity):
            raise PowerError("POWER_TASK_ID_UNCONFIRMED")
        return self.read_task_status(target, upid)

    def read_task_status(self, target: Target, upid: str) -> Literal["running", "ok", "failed"]:
        """Read the task whose complete UPID the action-specific caller verified."""
        status = self._call(target, "tasks/" + quote(upid, safe="") + "/status")
        if not isinstance(status, dict) or status.get("upid") != upid:
            raise PowerError("POWER_TASK_ID_UNCONFIRMED")
        if status.get("status") == "running":
            return "running"
        if status.get("status") != "stopped" or not status.get("exitstatus"):
            raise PowerError("POWER_TASK_UNCONFIRMED")
        return "ok" if status["exitstatus"] == "OK" else "failed"

    def rdp_ready(self, target: Target, *, host_override: str | None = None) -> bool:
        """Check the X.224 response and RDP security negotiation without logging in."""
        if self._targets.get(target.instance_id) != target:
            return False
        if isinstance(target, RegisteredTarget) and not host_override:
            return False
        endpoint = (target.rdp_host, target.rdp_port)
        if self.config.dynamic_rdp:
            current = _current_rdp_endpoint(self.config.endpoint_digest(target))
            if current is None:
                return False
            endpoint = current
        elif self.config.rdp_endpoints is not None:
            if target.instance_id not in self.config.rdp_endpoints:
                return False
            endpoint = self.config.rdp_endpoints[target.instance_id]
        if host_override is not None:
            from app.proxmox.guest_network import AddressError, management_ip

            try:
                endpoint = (str(management_ip(host_override)), endpoint[1])
            except AddressError:
                return False
        request = bytes.fromhex("030000130ee00000000000010008000b000000")
        try:
            with socket.create_connection(endpoint, timeout=2) as sock:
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
