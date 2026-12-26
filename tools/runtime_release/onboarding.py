"""Bounded FE-013D host onboarding service.

This module is deliberately small at the trust boundary.  The API process can
only submit credentials for an existing operation through a private Unix
socket.  A root-owned job store records the accepted input, and one worker
advances the operation through a typed adapter.  The adapter is the only place
that knows how to call the existing catalog/configuration consumers.

The module has no database or web dependencies.  The API side owns operation
metadata and authorization; the host never trusts a role string from a socket
request.  The shared wire names are loaded from ``onboarding_contract.py`` so
the source checkout and the packaged runtime use the same protocol.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import ipaddress
import json
import os
import re
import secrets
import select
import socket
import stat
import struct
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from .core import ReleaseError, canonical_bytes, read_ordinary, sha256
from .config import CONTROLLED_CAPABILITY_KEY, DEFAULT_SCHEMA, parse_env
from .c2_shared import source as _C2_SOURCE


def _load_contract():
    """Load the exact shared contract in source and packaged layouts."""

    try:
        from . import onboarding_contract as contract  # type: ignore

        return contract
    except ImportError:
        pass
    try:
        from app import onboarding_contract as contract  # type: ignore

        return contract
    except ImportError:
        pass
    source = Path(__file__).resolve().parents[2] / "backend" / "app" / "onboarding_contract.py"
    if not source.is_file():
        raise ImportError("shared FE-013D onboarding contract is unavailable")
    spec = importlib.util.spec_from_file_location("_remote_ops_onboarding_contract", source)
    if spec is None or spec.loader is None:
        raise ImportError("shared FE-013D onboarding contract cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_CONTRACT = _load_contract()
PROTOCOL_VERSION = _CONTRACT.PROTOCOL_VERSION
MAX_REQUEST_BYTES = _CONTRACT.MAX_REQUEST_BYTES
RPC_TIMEOUT_SECONDS = _CONTRACT.RPC_TIMEOUT_SECONDS
RPC_ACTIONS = _CONTRACT.RPC_ACTIONS
DOMAIN_CLI_COMMAND = _CONTRACT.DOMAIN_CLI_COMMAND
DOMAIN_CLI_ACTIONS = _CONTRACT.DOMAIN_CLI_ACTIONS
OnboardingMode = _CONTRACT.OnboardingMode
OnboardingStatus = _CONTRACT.OnboardingStatus
OnboardingStage = _CONTRACT.OnboardingStage
PUBLIC_STATUSES = _CONTRACT.PUBLIC_STATUSES
TERMINAL_STATUSES = _CONTRACT.TERMINAL_STATUSES
REASON_CODES = _CONTRACT.REASON_CODES
RPC_REQUEST_FIELDS = _CONTRACT.RPC_REQUEST_FIELDS
CREATE_CREDENTIAL_FIELDS = _CONTRACT.CREATE_CREDENTIAL_FIELDS
UPDATE_CREDENTIAL_FIELDS = _CONTRACT.UPDATE_CREDENTIAL_FIELDS
USERNAME_ACTIONS = _CONTRACT.USERNAME_ACTIONS
DOMAIN_ACTIONS = _CONTRACT.DOMAIN_ACTIONS
CERTIFICATE_EXCEPTION_APPROVAL = getattr(
    _CONTRACT, "CERTIFICATE_EXCEPTION_APPROVAL", "COMPANY-TEST-RDP-EXCEPTION-20261020"
)
CERTIFICATE_POLICIES = frozenset(
    getattr(
        _CONTRACT,
        "CERTIFICATE_POLICIES",
        {"STRICT", "TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"},
    )
)
PUBLIC_CERTIFICATE_POLICIES = frozenset(
    getattr(_CONTRACT, "PUBLIC_CERTIFICATE_POLICIES", {"STRICT", "COMPANY_TEST_VM_EXCEPTION"})
)
COMPANY_CERTIFICATE_POLICY_KEY = "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED"


_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,255}\Z")
_SAFE_NODE_RE = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")
_EDIT_REJECTION_CODES = frozenset({"SOURCE_CHANGED", "TARGET_CHANGED"})
_NO_SECRET_KEYS = frozenset(
    {
        "password",
        "hostname",
        "port",
        "username",
        "domain",
        "credential_hmac",
        "hmac_sha256",
        "raw",
        "stdout",
        "stderr",
        "secret",
        "token",
    }
)


def _strict_bool(value: Any, *, default: bool | None = None) -> bool:
    if value is None and default is not None:
        return default
    if type(value) is bool:
        return value
    if isinstance(value, str) and value in {"true", "false"}:
        return value == "true"
    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")


def _configuration_identity(source_marker: str | None, enabled: bool) -> str | None:
    try:
        return _C2_SOURCE.configuration_identity(source_marker, enabled)
    except (AttributeError, TypeError, ValueError) as exc:
        raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from exc


def _policy_approval(policy: str) -> str | None:
    if policy == "COMPANY_TEST_VM_EXCEPTION":
        return CERTIFICATE_EXCEPTION_APPROVAL
    return None


def _freeze_policy_fields(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    required = {
        "certificate_policy",
        "certificate_exception_approval",
        "company_test_rdp_certificate_exception_enabled",
        "source_version_marker",
        "configuration_identity",
    }
    if not required <= set(value):
        return {}
    policy = value.get("certificate_policy")
    approval = value.get("certificate_exception_approval")
    enabled = value.get("company_test_rdp_certificate_exception_enabled")
    marker = value.get("source_version_marker")
    identity = value.get("configuration_identity")
    if policy not in CERTIFICATE_POLICIES or approval != _policy_approval(policy):
        raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
    if type(enabled) is not bool or not isinstance(marker, str) or not _UUID_RE.fullmatch(marker):
        raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
    if identity != _configuration_identity(marker, enabled):
        raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
    if policy == "COMPANY_TEST_VM_EXCEPTION" and not enabled:
        raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
    return {key: value[key] for key in required}


def _acceptance_fields(value: Mapping[str, Any] | None) -> dict[str, Any]:
    # The acceptance wire is deliberately the exact five-field policy proof.
    # Actor/target identity is independently checked by the domain CLI and its
    # locked operation row; it is never copied into the root job proof.
    return _freeze_policy_fields(value)


def _journal_safe(value: Any, *, key: str = "") -> Any:
    """Make a bounded, non-secret journal projection.

    CLI helpers attach captured streams under private underscore keys.  They
    are written only to the root-private raw files, never into JSON journal
    records.  Nested mappings are handled as well so a future adapter cannot
    accidentally serialize a password-shaped field.
    """

    if key.startswith("_") or key.lower() in _NO_SECRET_KEYS:
        return None
    if isinstance(value, bytes):
        return {"bytes": len(value), "sha256": sha256(value)}
    if isinstance(value, Mapping):
        return {
            str(k): item
            for k, raw in value.items()
            if not str(k).startswith("_") and str(k).lower() not in _NO_SECRET_KEYS
            for item in [_journal_safe(raw, key=str(k))]
        }
    if isinstance(value, (list, tuple)):
        return [_journal_safe(item, key=key) for item in value]
    if isinstance(value, (str, int, bool, type(None), float)):
        return value
    return str(value)


class OnboardingProtocolError(ReleaseError):
    """A fixed, public protocol failure without echoed input."""


class OnboardingSecurityError(ReleaseError):
    """A fixed, private host identity or filesystem failure."""


class OnboardingEffectUnknown(ReleaseError):
    """An external effect was issued but cannot be proven from journal facts."""


def _error(code: str) -> ReleaseError:
    return ReleaseError(code)


def _canonical_uuid(value: Any, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
        raise _error("PROTOCOL_INVALID")
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError):
        raise _error("PROTOCOL_INVALID") from None
    return value


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def parse_json_frame(raw: bytes) -> dict[str, Any]:
    """Parse one bounded newline-delimited JSON request/response frame."""

    if len(raw) > MAX_REQUEST_BYTES or not raw.endswith(b"\n"):
        raise _error("PROTOCOL_INVALID")
    body = raw[:-1]
    try:
        value = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_strict_object_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except (UnicodeError, ValueError, TypeError):
        raise _error("PROTOCOL_INVALID") from None
    if not isinstance(value, dict):
        raise _error("PROTOCOL_INVALID")
    return value


def encode_json_frame(value: Mapping[str, Any]) -> bytes:
    try:
        raw = json.dumps(
            dict(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8") + b"\n"
    except (TypeError, ValueError):
        raise _error("PROTOCOL_INVALID") from None
    if len(raw) > MAX_REQUEST_BYTES:
        raise _error("PROTOCOL_INVALID")
    return raw


def _read_frame(connection: socket.socket) -> bytes:
    data = bytearray()
    while len(data) <= MAX_REQUEST_BYTES:
        chunk = connection.recv(min(4096, MAX_REQUEST_BYTES + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        if b"\n" in chunk:
            if data[-1:] != b"\n" or data.count(b"\n") != 1:
                raise _error("PROTOCOL_INVALID")
            break
    if len(data) > MAX_REQUEST_BYTES or not data.endswith(b"\n"):
        raise _error("PROTOCOL_INVALID")
    return bytes(data)


def _send_frame(connection: socket.socket, value: Mapping[str, Any]) -> None:
    connection.sendall(encode_json_frame(value))


def _safe_string(value: Any, *, name: str, maximum: int, required: bool = True) -> str:
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value or "\r" in value or "\n" in value:
        raise _error("INVALID_INPUT")
    if required and not value:
        raise _error("INVALID_INPUT")
    return value


def _connection_host(value: Any) -> str:
    host = _safe_string(value, name="hostname", maximum=255)
    if "%" in host:
        raise _error("INVALID_INPUT")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (
            len(host) > 253
            or re.fullmatch(r"[0-9.]+", host)
            or not all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in host.split(".")
            )
        ):
            raise _error("INVALID_INPUT") from None
    return host


def _property_value(encoded: str) -> str:
    replacements = {"t": "\t", "r": "\r", "n": "\n", "f": "\f"}
    decoded = []
    index = 0
    while index < len(encoded):
        char = encoded[index]
        index += 1
        if char != "\\":
            decoded.append(char)
            continue
        if index == len(encoded):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        escaped = encoded[index]
        index += 1
        if escaped == "u":
            digits = encoded[index:index + 4]
            if not re.fullmatch("[a-fA-F0-9]{4}", digits):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            decoded.append(chr(int(digits, 16)))
            index += 4
        else:
            decoded.append(replacements.get(escaped, escaped))
    try:
        return "".join(decoded).encode("utf-16-le", "surrogatepass").decode("utf-16-le")
    except UnicodeError:
        raise OnboardingEffectUnknown("SOURCE_CHANGED") from None


def _rdp_negotiation(address: str, port: int) -> bool:
    """Read only the X.224 security selection. No cookies, credentials or RDP session."""
    try:
        deadline = time.monotonic() + 1.5
        with socket.create_connection((address, port), timeout=1.5) as channel:
            channel.sendall(bytes.fromhex("030000130ee00000000000010008000b000000"))
            packet = bytearray()
            while len(packet) < 19:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                channel.settimeout(remaining)
                part = channel.recv(19 - len(packet))
                if not part:
                    return False
                packet.extend(part)
            return (packet[:6] == bytes.fromhex("030000130ed0")
                    and packet[11] == 2 and packet[13:15] == b"\x08\x00"
                    and int.from_bytes(packet[15:], "little") in (2, 8))
    except OSError:
        return False


def _connection_values(raw: bytes, connection_id: str, policy: str) -> dict[str, Any]:
    fields: dict[str, str] = {}
    seen: set[str] = set()
    prefix = f"connection.{connection_id}.parameter."
    for line in re.split(r"\r\n?|\n", raw.decode("iso-8859-1")):
        stripped = line.lstrip(" \t\f")
        if not stripped or stripped.startswith(("#", "!")):
            continue
        key, separator, encoded = stripped.partition("=")
        key = key.rstrip(" \t\f")
        if (
            not separator or not re.fullmatch(r"connection\.[A-Za-z0-9._-]+", key)
            or key in seen or (len(encoded) - len(encoded.rstrip("\\"))) % 2
        ):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        seen.add(key)
        if not key.startswith(prefix) and key != f"connection.{connection_id}.protocol":
            continue
        name = key[len(prefix):] if key.startswith(prefix) else "protocol"
        if name in fields or name not in {
            "protocol", "hostname", "port", "username", "password", "domain", "security", "ignore-cert"
        }:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        value = _property_value(encoded.lstrip(" \t\f"))
        if not value.strip():
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        fields[name] = value if name != "password" else "present"
    if (
        fields.get("protocol") != "rdp" or fields.get("security") != "nla"
        or "password" not in fields
        or not re.fullmatch("[0-9]{1,5}", fields.get("port", ""))
        or not 1 <= int(fields["port"]) <= 65535
        or ("ignore-cert" in fields and fields["ignore-cert"] != "true")
        or (policy == "STRICT" and "ignore-cert" in fields)
        or (policy == "COMPANY_TEST_VM_EXCEPTION" and "ignore-cert" not in fields)
        or policy not in CERTIFICATE_POLICIES
    ):
        raise OnboardingEffectUnknown("SOURCE_CHANGED")
    try:
        return {
            "hostname": _connection_host(fields.get("hostname")),
            "port": int(fields["port"]),
            "username": _safe_string(fields.get("username"), name="username", maximum=255),
            "domain": _safe_string(fields["domain"], name="domain", maximum=255)
            if "domain" in fields else None,
        }
    except ReleaseError:
        raise OnboardingEffectUnknown("SOURCE_CHANGED") from None


def validate_credentials(value: Any) -> dict[str, Any]:
    """Validate CREATE or CREDENTIAL_UPDATE input without deciding its mode.

    The mode is returned by the trusted API domain CLI.  The socket therefore
    accepts only one of the two frozen credential shapes and never accepts a
    target, actor, path, command, or role field.
    """

    if not isinstance(value, dict):
        raise _error("INVALID_INPUT")
    keys = set(value)
    is_create = keys == set(CREATE_CREDENTIAL_FIELDS)
    is_update = "username_action" in keys or "domain_action" in keys
    if is_create == is_update:
        raise _error("INVALID_INPUT")
    result: dict[str, Any] = {}
    if is_create:
        result["hostname"] = _safe_string(value.get("hostname"), name="hostname", maximum=255)
        port = value.get("port")
        if type(port) is not int or not 1 <= port <= 65535:
            raise _error("INVALID_INPUT")
        result["port"] = port
        result["username"] = _safe_string(value.get("username"), name="username", maximum=255)
        result["password"] = _safe_string(value.get("password"), name="password", maximum=4096)
        domain = value.get("domain")
        if domain is not None:
            domain = _safe_string(domain, name="domain", maximum=255, required=False)
        result["domain"] = domain or None
        return result
    required = {"username_action", "domain_action"}
    if not required <= keys or not keys <= set(UPDATE_CREDENTIAL_FIELDS):
        raise _error("INVALID_INPUT")
    if "revision" in keys:
        revision = value["revision"]
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise _error("INVALID_INPUT")
        result["revision"] = revision
    elif "hostname" in keys or "port" in keys or not value.get("password"):
        raise _error("INVALID_INPUT")
    if value.get("password") not in (None, ""):
        result["password"] = _safe_string(value["password"], name="password", maximum=4096)
    if "hostname" in keys:
        result["hostname"] = _connection_host(value["hostname"])
    if "port" in keys:
        port = value["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            raise _error("INVALID_INPUT")
        result["port"] = port
    username_action = value.get("username_action")
    domain_action = value.get("domain_action")
    if (
        not isinstance(username_action, str) or username_action not in USERNAME_ACTIONS
        or not isinstance(domain_action, str) or domain_action not in DOMAIN_ACTIONS
        or (username_action == domain_action == "KEEP" and not {"hostname", "port", "password"} & result.keys())
    ):
        raise _error("INVALID_INPUT")
    result["username_action"] = username_action
    result["domain_action"] = domain_action
    if username_action == "SET":
        result["username"] = _safe_string(value.get("username"), name="username", maximum=255)
    elif "username" in keys:
        raise _error("INVALID_INPUT")
    if domain_action == "SET":
        result["domain"] = _safe_string(value.get("domain"), name="domain", maximum=255)
    elif domain_action == "CLEAR":
        if "domain" in keys and value.get("domain") not in (None, ""):
            raise _error("INVALID_INPUT")
        result["domain"] = None
    elif "domain" in keys:
        raise _error("INVALID_INPUT")
    return result


def _public_credentials_shape(value: Mapping[str, Any]) -> str:
    keys = set(value)
    if keys == set(CREATE_CREDENTIAL_FIELDS):
        return "CREATE"
    if {"username_action", "domain_action"} <= keys and {"password", "revision"} & keys:
        return "CREDENTIAL_UPDATE"
    return "INVALID"


def _public_projection(value: Mapping[str, Any]) -> dict[str, Any]:
    """Copy only fixed non-secret result fields."""

    allowed = {
        "version",
        "ok",
        "action",
        "operation_id",
        "status",
        "stage",
        "reason_code",
        "sequence",
        "credentials_received",
        "backend_reachable",
        "accepted",
        "generation",
        "result_instance_id",
        "retry_of",
    }
    result: dict[str, Any] = {}
    for key, item in value.items():
        if key not in allowed or isinstance(item, (str, int, bool, type(None))):
            if key in allowed:
                result[key] = item
    return result


@dataclass(frozen=True)
class PeerCredentials:
    pid: int
    uid: int
    gid: int


@dataclass(frozen=True)
class ApiContainerIdentity:
    """Stable identity of the unique API container process on the host."""

    pid: int
    uid: int
    gid: int | None = None
    pid_starttime: str | None = None
    pid_namespace: str | None = None
    cgroup_sha256: str | None = None
    container_id: str | None = None


def read_socket_peer(connection: socket.socket) -> PeerCredentials:
    if os.name != "posix" or not hasattr(socket, "SO_PEERCRED"):
        raise OnboardingSecurityError("PEER_FORBIDDEN")
    try:
        raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, gid = struct.unpack("3i", raw)
    except (OSError, struct.error):
        raise OnboardingSecurityError("PEER_FORBIDDEN") from None
    if pid <= 0 or uid < 0 or gid < 0:
        raise OnboardingSecurityError("PEER_FORBIDDEN")
    return PeerCredentials(pid=pid, uid=uid, gid=gid)


def _proc_starttime(pid: int) -> str:
    raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    tail = raw.rsplit(")", 1)[1].split()
    if len(tail) <= 19:
        raise ValueError
    return tail[19]


def _proc_uid_gid(pid: int) -> tuple[int, int]:
    values: dict[str, int] = {}
    for line in Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines():
        if line.startswith(("Uid:", "Gid:")):
            name, raw = line.split(":", 1)
            values[name] = int(raw.split()[0])
    return values["Uid"], values["Gid"]


def _proc_identity(pid: int) -> ApiContainerIdentity:
    uid, gid = _proc_uid_gid(pid)
    namespace = os.readlink(f"/proc/{pid}/ns/pid")
    cgroup = Path(f"/proc/{pid}/cgroup").read_bytes()
    return ApiContainerIdentity(
        pid=pid,
        uid=uid,
        gid=gid,
        pid_starttime=_proc_starttime(pid),
        pid_namespace=namespace,
        cgroup_sha256=hashlib.sha256(cgroup).hexdigest(),
    )


class PeerIdentityVerifier(Protocol):
    def verify(self, peer: PeerCredentials) -> None: ...


class ProcPeerIdentityVerifier:
    """Bind SO_PEERCRED to a fresh, unique API container identity.

    ``identity_provider`` must resolve the currently unique API container
    through the trusted runtime (normally Docker inspect).  The request never
    supplies or overrides this identity.
    """

    def __init__(self, identity_provider: Callable[[], ApiContainerIdentity]):
        self.identity_provider = identity_provider

    def verify(self, peer: PeerCredentials) -> None:
        try:
            expected = self.identity_provider()
            observed = _proc_identity(peer.pid)
        except (OSError, ValueError, KeyError, TypeError):
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE") from None
        if (
            peer.pid != expected.pid
            or peer.uid != expected.uid
            or expected.gid is not None and peer.gid != expected.gid
            or observed.uid != expected.uid
            or expected.gid is not None and observed.gid != expected.gid
            or expected.pid_starttime is None
            or observed.pid_starttime != expected.pid_starttime
            or expected.pid_namespace is None
            or observed.pid_namespace != expected.pid_namespace
            or expected.cgroup_sha256 is None
            or observed.cgroup_sha256 != expected.cgroup_sha256
        ):
            raise OnboardingSecurityError("PEER_FORBIDDEN")


class DockerApiIdentityProvider:
    """Read the unique API container identity without accepting commands."""

    def __init__(self, *, project: str, working_dir: Path, expected_uid: int, expected_gid: int | None = None, expected_source_commit: str | None = None, docker: str = "docker"):
        self.project = project
        self.working_dir = Path(working_dir)
        self.expected_uid = expected_uid
        self.expected_gid = expected_gid
        self.expected_source_commit = expected_source_commit
        self.docker = docker

    def _run(self, args: Sequence[str]) -> bytes:
        try:
            completed = subprocess.run(
                [self.docker, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=RPC_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE") from None
        if completed.returncode != 0 or len(completed.stdout) > 512 * 1024:
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        return completed.stdout

    def __call__(self) -> ApiContainerIdentity:
        raw = self._run(
            [
                "ps",
                "-q",
                "--no-trunc",
                "--filter",
                f"label=com.docker.compose.project={self.project}",
                "--filter",
                "label=com.docker.compose.service=api",
            ]
        )
        ids = raw.decode("ascii").split()
        if len(ids) != 1 or not re.fullmatch(r"[0-9a-f]{64}", ids[0]):
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        try:
            rows = json.loads(self._run(["inspect", ids[0]]).decode("utf-8"))
            row = rows[0]
            labels = row["Config"]["Labels"]
            if (
                row["Id"] != ids[0]
                or row["State"]["Running"] is not True
                or labels.get("com.docker.compose.project") != self.project
                or labels.get("com.docker.compose.service") != "api"
                or labels.get("com.docker.compose.project.working_dir") != str(self.working_dir)
                or self.expected_source_commit is not None
                and labels.get("org.opencontainers.image.revision") != self.expected_source_commit
                or not isinstance(row["State"]["Pid"], int)
                or row["State"]["Pid"] <= 0
            ):
                raise ValueError
            observed = _proc_identity(row["State"]["Pid"])
            if observed.uid != self.expected_uid or (
                self.expected_gid is not None and observed.gid != self.expected_gid
            ):
                raise ValueError
            return ApiContainerIdentity(
                pid=observed.pid,
                uid=observed.uid,
                gid=observed.gid,
                pid_starttime=observed.pid_starttime,
                pid_namespace=observed.pid_namespace,
                cgroup_sha256=observed.cgroup_sha256,
                container_id=ids[0],
            )
        except (OSError, UnicodeError, ValueError, KeyError, IndexError, TypeError, json.JSONDecodeError):
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE") from None


@dataclass(frozen=True)
class AdapterResult:
    status: str
    stage: str
    reason_code: str = "NONE"
    fields: Mapping[str, Any] = field(default_factory=dict)
    clear_credentials: bool = False
    retry_after_seconds: float | None = None


class OnboardingAdapter(Protocol):
    def authorize_submission(self, operation_id: str, credentials: Mapping[str, Any]) -> Mapping[str, Any] | None: ...

    def execute(self, job: Mapping[str, Any], credentials: Mapping[str, Any], context: "ExecutionContext") -> AdapterResult: ...

    def confirm(self, job: Mapping[str, Any], credentials: Mapping[str, Any], context: "ExecutionContext") -> AdapterResult: ...


class JobStore:
    """Root-private durable job and HMAC store."""

    def __init__(self, root: Path, *, hmac_key_path: Path | None = None, require_root: bool = True):
        self.asset_store = None
        self.root = Path(root)
        self.hmac_key_path = Path(hmac_key_path or self.root / "hmac.key")
        self.worker_lock_path = self.root / "worker.lock"
        self._worker_lock_fd: int | None = None
        self.require_root = require_root
        self.service_boot_id = self._read_service_boot_id()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.root.chmod(0o700)
        except OSError:
            if require_root:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
        self._secure_directory(self.root)
        self._key = self._load_or_create_key()
        self._lock = threading.RLock()

    def acquire_worker_lock(self) -> None:
        if os.name != "posix":
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        if self._worker_lock_fd is not None:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        try:
            import fcntl

            fd = os.open(
                self.worker_lock_path,
                os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            info = self.worker_lock_path.lstat()
            if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
                os.close(fd)
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
            self._worker_lock_fd = fd
        except OSError:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None

    def release_worker_lock(self) -> None:
        fd, self._worker_lock_fd = self._worker_lock_fd, None
        if fd is None:
            return
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
        except (ImportError, OSError):
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    @staticmethod
    def _read_service_boot_id() -> str:
        if os.name == "posix":
            try:
                value = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
                if _UUID_RE.fullmatch(value):
                    return value
            except (OSError, UnicodeError):
                pass
        return uuid.uuid4().hex

    def _secure_directory(self, path: Path) -> None:
        try:
            mode = stat.S_IMODE(path.lstat().st_mode)
            if path.is_symlink() or not path.is_dir() or os.name == "posix" and mode != 0o700:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            if os.name == "posix":
                if self.require_root and os.geteuid() != 0:
                    raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
                if self.require_root and path.lstat().st_uid != 0:
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        except OSError:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None

    def _load_or_create_key(self) -> bytes:
        parent = self.hmac_key_path.parent
        self._secure_directory(parent)
        try:
            if self.hmac_key_path.is_symlink() or not self.hmac_key_path.is_file():
                if self.hmac_key_path.exists():
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                fd = os.open(self.hmac_key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                try:
                    os.write(fd, secrets.token_bytes(32))
                    os.fsync(fd)
                finally:
                    os.close(fd)
            item = self.hmac_key_path.lstat()
            if os.name == "posix" and (stat.S_IMODE(item.st_mode) != 0o600 or (self.require_root and item.st_uid != 0)):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            key = self.hmac_key_path.read_bytes()
            if len(key) != 32:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            return key
        except FileExistsError:
            return self._load_or_create_key()
        except OSError:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None

    @staticmethod
    def _atomic_write(path: Path, raw: bytes, *, mode: int = 0o600) -> None:
        temporary = path.with_name(path.name + f".tmp-{os.getpid()}-{secrets.token_hex(4)}")
        fd = -1
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode)
            with os.fdopen(fd, "wb") as stream:
                fd = -1
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            try:
                directory_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    @staticmethod
    def _read_mapping(path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_strict_object_pairs)
        except (OSError, UnicodeError, ValueError, TypeError):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
        if not isinstance(value, dict):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        return value

    def _job_dir(self, operation_id: str) -> Path:
        return self.root / operation_id

    def _job_json(self, operation_id: str) -> Path:
        return self._job_dir(operation_id) / "job.json"

    def _credentials_json(self, operation_id: str) -> Path:
        return self._job_dir(operation_id) / "credentials.json"

    def _hmac(self, credentials: Mapping[str, Any]) -> str:
        return hmac.new(self._key, canonical_bytes(credentials), hashlib.sha256).hexdigest()

    def create_or_replay(
        self,
        operation_id: str,
        credentials: Mapping[str, Any],
        *,
        frozen_policy: Mapping[str, Any] | None = None,
        rejected_edit: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        with self._lock:
            digest = self._hmac(credentials)
            directory = self._job_dir(operation_id)
            if directory.exists() or directory.is_symlink():
                if directory.is_symlink() or not directory.is_dir():
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                job = self.load_job(operation_id)
                if not hmac.compare_digest(str(job.get("credential_hmac", "")), digest):
                    raise _error("CREDENTIAL_INPUT_CONFLICT")
                return job, True
            if rejected_edit is not None and (
                rejected_edit not in _EDIT_REJECTION_CODES
                or "revision" not in credentials
                or _public_credentials_shape(credentials) != "CREDENTIAL_UPDATE"
                or frozen_policy is not None
            ):
                raise _error("PROTOCOL_INVALID")
            protected = self.asset_store is not None
            pending = self.root / (".input-" + uuid.uuid4().hex) if protected else directory
            try:
                pending.mkdir(mode=0o700)
                self._secure_directory(pending)
            except FileExistsError:
                return self.create_or_replay(
                    operation_id, credentials, frozen_policy=frozen_policy, rejected_edit=rejected_edit
                )
            now = time.time()
            frozen = _acceptance_fields(frozen_policy)
            job = {
                "version": 1,
                "operation_id": operation_id,
                "status": "FAILED" if rejected_edit else OnboardingStatus.QUEUED.value,
                "stage": "FAILED" if rejected_edit else OnboardingStage.ACCEPTED.value,
                "reason_code": rejected_edit or "NONE",
                "sequence": 1 if rejected_edit else 0,
                "credentials_received": rejected_edit is None,
                "credential_hmac": digest,
                "created_at": now,
                "updated_at": now,
                "boot_id": self.service_boot_id,
                **frozen,
            }
            if rejected_edit is None:
                raw = canonical_bytes(dict(credentials))
                if protected:
                    from .asset_store import seal
                    job["sealed_input"] = True
                    if "revision" in credentials:
                        job["asset_edit"] = True
                    raw = seal(self.asset_store._key(), raw, ("job:" + operation_id).encode())
                self._atomic_write(pending / "credentials.json", raw)
            self._atomic_write(pending / "job.json", canonical_bytes(job))
            if protected:
                from .asset_store import _sync
                _sync(pending)
                pending.rename(directory)
                _sync(self.root)
            self.append_journal(operation_id, {
                "event": "EDIT_REJECTED" if rejected_edit else "ACCEPTED",
                "stage": job["stage"], "status": job["status"],
                **({"reason_code": rejected_edit} if rejected_edit else {}),
            })
            return job, False

    def existing_replay(self, operation_id: str, credentials: Mapping[str, Any]) -> dict[str, Any] | None:
        """Return an existing job after HMAC verification without creating one."""

        with self._lock:
            directory = self._job_dir(operation_id)
            if not directory.exists():
                return None
            if directory.is_symlink() or not directory.is_dir():
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            job = self.load_job(operation_id)
            digest = self._hmac(credentials)
            if not hmac.compare_digest(str(job.get("credential_hmac", "")), digest):
                raise _error("CREDENTIAL_INPUT_CONFLICT")
            return job

    def confirm_missing_input(self, operation_id: str, cli: FixedDomainCli) -> dict[str, Any]:
        response = cli.invoke("inspect", operation_id, {})
        operation = response.get("operation", {})
        with self._lock:
            destination = self._job_dir(operation_id)
            if destination.exists() or destination.is_symlink():
                if destination.is_symlink():
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                return self.load_job(operation_id)
            if (
                not isinstance(operation, Mapping)
                or operation.get("id") != operation_id
                or operation.get("mode") != "CREDENTIAL_UPDATE"
                or operation.get("status") != "AWAITING_INPUT"
                or operation.get("stage") != "AWAITING_INPUT"
                or operation.get("credentials_received") is not False
                or operation.get("last_host_sequence") != 0
                or "asset_update" not in response or response["asset_update"] is not None
                or response.get("authorization") is not None
            ):
                raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
            now = time.time()
            record = {
                "version": 1, "operation_id": operation_id, "status": "FAILED",
                "stage": "FAILED", "reason_code": "INPUT_NOT_RECEIVED",
                "sequence": 1, "credentials_received": False, "mode": "CREDENTIAL_UPDATE",
                "created_at": now, "updated_at": now, "boot_id": self.service_boot_id,
            }
            from .asset_store import _sync
            pending = self.root / (".unreceived-" + uuid.uuid4().hex)
            pending.mkdir(mode=0o700)
            self._atomic_write(pending / "job.json", canonical_bytes(record))
            _sync(pending)
            pending.rename(destination)
            _sync(self.root)
            self.append_journal(operation_id, {"event": "INPUT_NOT_RECEIVED", "status": "FAILED"})
            return record

    def load_job(self, operation_id: str) -> dict[str, Any]:
        with self._lock:
            path = self._job_json(operation_id)
            if not path.is_file() or path.is_symlink():
                raise _error("OPERATION_NOT_FOUND")
            job = self._read_mapping(path)
            if job.get("operation_id") != operation_id or job.get("version") != 1:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            job.setdefault("job_dir", str(path.parent))
            return job

    def load_credentials(self, operation_id: str) -> dict[str, Any]:
        with self._lock:
            path = self._credentials_json(operation_id)
            if not path.is_file() or path.is_symlink() or (
                os.name == "posix" and stat.S_IMODE(path.lstat().st_mode) != 0o600
            ):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            job = self.load_job(operation_id)
            if job.get("asset_edit") is True or job.get("sealed_input") is True:
                from .asset_store import unseal
                if self.asset_store is None:
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                raw = unseal(self.asset_store._key(), path.read_bytes(), ("job:" + operation_id).encode())
                value = json.loads(raw, object_pairs_hook=_strict_object_pairs)
            else:
                value = self._read_mapping(path)
            if not isinstance(value, dict) or self._hmac(value) != job.get("credential_hmac"):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            return value

    def update_job(self, operation_id: str, **changes: Any) -> dict[str, Any]:
        with self._lock:
            job = self.load_job(operation_id)
            old_seq = job.get("sequence")
            if type(old_seq) is not int or old_seq < 0:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            job.update(changes)
            job["sequence"] = old_seq + 1
            job["updated_at"] = time.time()
            self._atomic_write(self._job_json(operation_id), canonical_bytes(job))
            return job

    def append_journal(self, operation_id: str, event: Mapping[str, Any]) -> None:
        with self._lock:
            directory = self._job_dir(operation_id)
            self._secure_directory(directory)
            path = directory / "journal.jsonl"
            item = {
                "version": 1,
                "operation_id": operation_id,
                "recorded_at": time.time(),
                "pid": os.getpid(),
                "boot_id": self.service_boot_id,
                **{
                    str(key): _journal_safe(value, key=str(key))
                    for key, value in event.items()
                    if str(key).lower() not in _NO_SECRET_KEYS and not str(key).startswith("_")
                },
            }
            # canonical_bytes already emits exactly one terminal newline;
            # appending another creates a blank frame that strict journal()
            # parsing correctly rejects.
            raw = canonical_bytes(item)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
            try:
                os.write(fd, raw)
                os.fsync(fd)
            finally:
                os.close(fd)

    def journal(self, operation_id: str) -> list[dict[str, Any]]:
        path = self._job_dir(operation_id) / "journal.jsonl"
        if not path.exists():
            return []
        try:
            rows = [parse_json_frame(line) for line in path.read_bytes().splitlines(keepends=True)]
        except (OSError, ReleaseError):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
        return rows

    def clear_credentials(self, operation_id: str) -> None:
        with self._lock:
            path = self._credentials_json(operation_id)
            if path.exists():
                if path.is_symlink():
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                path.unlink()
                self.append_journal(operation_id, {"event": "CREDENTIALS_CLEARED"})

    def existing_jobs(self) -> list[dict[str, Any]]:
        result = []
        for path in sorted(self.root.iterdir(), key=lambda item: item.name):
            if not path.is_dir() or not _UUID_RE.fullmatch(path.name):
                continue
            try:
                result.append(self.load_job(path.name))
            except ReleaseError:
                continue
        return result


@dataclass
class ExecutionContext:
    store: JobStore
    operation_id: str
    _last_call_id: str | None = field(default=None, init=False, repr=False)

    def transition(self, *, status: str, stage: str, reason_code: str = "NONE", **fields: Any) -> dict[str, Any]:
        if status not in PUBLIC_STATUSES or stage not in {item.value for item in OnboardingStage}:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        safe = {key: value for key, value in fields.items() if key not in _NO_SECRET_KEYS}
        job = self.store.update_job(self.operation_id, status=status, stage=stage, reason_code=reason_code, **safe)
        self.store.append_journal(self.operation_id, {"event": "STATE", "status": status, "stage": stage, "reason_code": reason_code, **safe})
        return job

    def intent(self, *, stage: str, argv: Sequence[str], effect: str) -> str:
        if stage not in {item.value for item in OnboardingStage}:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        if any(not isinstance(item, str) or not item or len(item) > 256 or "\x00" in item for item in argv):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        call_id = str(uuid.uuid4())
        try:
            pid_starttime = _proc_starttime(os.getpid()) if os.name == "posix" else None
        except (OSError, ValueError):
            pid_starttime = None
        self.store.append_journal(
            self.operation_id,
            {
                "event": "INTENT",
                "call_id": call_id,
                "stage": stage,
                "effect": effect,
                "argv": list(argv),
                "pid": os.getpid(),
                "pid_starttime": pid_starttime,
                "boot_id": self.store.service_boot_id,
                "start_monotonic_ns": time.monotonic_ns(),
            },
        )
        self._last_call_id = call_id
        return call_id

    def result(
        self,
        *,
        stage: str,
        result: Mapping[str, Any],
        stdout: bytes = b"",
        stderr: bytes = b"",
        call_id: str | None = None,
    ) -> None:
        call_id = call_id or self._last_call_id
        if not isinstance(call_id, str) or not _UUID_RE.fullmatch(call_id):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        if type(stdout) is not bytes or type(stderr) is not bytes:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        directory = self.store._job_dir(self.operation_id)
        raw_root = directory / "raw"
        raw_root.mkdir(mode=0o700, exist_ok=True)
        if raw_root.is_symlink():
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        raw_dir = raw_root / call_id
        # One result owns one immutable directory. A duplicate result cannot
        # replace original bytes, including after a partial writer crash.
        raw_dir.mkdir(mode=0o700)
        raw_files: dict[str, dict[str, Any]] = {}
        for name, data in (("out", stdout), ("err", stderr)):
            path = raw_dir / f"{name}.bin"
            JobStore._atomic_write(path, data)
            raw_files[name] = {
                "path": str(path),
                "length": len(data),
                "sha256": sha256(data),
            }
        safe = _journal_safe(dict(result))
        self.store.append_journal(
            self.operation_id,
            {
                "event": "RESULT",
                "call_id": call_id,
                "stage": stage,
                "result": safe,
                "raw_files": raw_files,
                "completed_monotonic_ns": time.monotonic_ns(),
                "stdout_sha256": sha256(stdout),
                "stderr_sha256": sha256(stderr),
            },
        )


class FixedDomainCli:
    """Run only the fixed API-container resource-onboarding command."""

    def __init__(
        self,
        *,
        container_id: str | None = None,
        container_provider: Callable[[], ApiContainerIdentity] | None = None,
        runner: Callable[..., Any] | None = None,
    ):
        if container_id is None and container_provider is None:
            raise ValueError("API container identity is required")
        if container_id is not None and not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise ValueError("invalid API container id")
        self.container_id = container_id
        self.container_provider = container_provider
        self.runner = runner or subprocess.run

    def _current_container_id(self) -> str:
        value = self.container_id
        if self.container_provider is not None:
            identity = self.container_provider()
            value = identity.container_id
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        return value

    def argv(self, action: str, operation_id: str) -> list[str]:
        if action not in DOMAIN_CLI_ACTIONS:
            raise _error("PROTOCOL_INVALID")
        _canonical_uuid(operation_id)
        return [
            "docker",
            "exec",
            "-i",
            self._current_container_id(),
            "/usr/local/bin/remote-ops-runtime-env",
            "python",
            "-m",
            "app.cli",
            DOMAIN_CLI_COMMAND,
            action,
            "--operation-id",
            operation_id,
        ]

    def invoke(self, action: str, operation_id: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        argv = self.argv(action, operation_id)
        raw_input = canonical_bytes(dict(payload or {}))
        if len(raw_input) > MAX_REQUEST_BYTES:
            raise _error("PROTOCOL_INVALID")
        try:
            completed = self.runner(
                argv,
                input=raw_input,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=RPC_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise OnboardingEffectUnknown("HOST_IDENTITY_UNAVAILABLE") from None
        stdout = bytes(getattr(completed, "stdout", b"") or b"")
        stderr = bytes(getattr(completed, "stderr", b"") or b"")
        try:
            response = parse_json_frame(stdout if stdout.endswith(b"\n") else stdout + b"\n")
        except ReleaseError:
            error = OnboardingEffectUnknown("CONFIG_EFFECT_UNKNOWN")
            error._stdout = stdout
            error._stderr = stderr
            error._exit_code = completed.returncode
            raise error from None
        response["_exit_code"] = completed.returncode
        response["_caller_pid"] = os.getpid()
        response["_caller_pid_starttime"] = _proc_starttime(os.getpid()) if os.name == "posix" else None
        response["_caller_boot_id"] = JobStore._read_service_boot_id()
        if completed.returncode != 0:
            # The API CLI owns the fixed reason.  Preserve only a reason from
            # the shared finite vocabulary; never expose stderr or arbitrary
            # process output across the root/API boundary.
            reason = response.get("reason_code")
            if not isinstance(reason, str) or reason not in REASON_CODES:
                reason = response.get("code")
            if not isinstance(reason, str) or reason not in REASON_CODES:
                reason = "CONFIG_EFFECT_UNKNOWN"
            error = OnboardingEffectUnknown(reason)
            error._stdout = stdout
            error._stderr = stderr
            error._exit_code = completed.returncode
            raise error
        if response.get("operation_id") not in (None, operation_id):
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        response["_stdout"] = stdout
        response["_stderr"] = stderr
        return response


class RuntimeApplicationConfigWorkflow:
    """Bridge onboarding to the existing formal config operation engine.

    The workflow deliberately publishes a candidate catalog only from the
    engine's file-publisher phase and always includes Guacamole as an actual
    consumer.  It does not invent a second config format or a second control
    lock.  ``confirm`` accepts only the exact formal operation journal and
    delegates to the engine's bounded finalization path.
    """

    def __init__(self, *, application: Any, catalog_path: Path):
        self.application = application
        self.catalog_path = Path(catalog_path)

    @staticmethod
    def _result_mapping(value: Any) -> dict[str, Any]:
        if hasattr(value, "as_dict") and callable(value.as_dict):
            value = value.as_dict()
        if isinstance(value, Mapping):
            return {str(key): item for key, item in value.items() if isinstance(item, (str, int, bool, type(None), float, list, tuple, dict))}
        return {"status": "UNKNOWN", "reason_code": "CONFIG_EFFECT_UNKNOWN"}

    def current_declarations(self) -> list[dict[str, Any]]:
        current = self.application.store.current()
        if current is None:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        revision = self.application.store.read_revision(current.revision)
        raw = revision.values.get("APP_REGISTRATION_SOURCE_JSON")
        if not isinstance(raw, str) or not raw:
            return []
        try:
            payload = json.loads(raw)
            declarations = payload["declarations"]
        except (KeyError, TypeError, ValueError):
            raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
        if not isinstance(declarations, list):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        return [dict(item) for item in declarations if isinstance(item, Mapping)]

    def current_config_evidence(
        self,
        operation_id: str,
        *,
        formal_operation_id: str | None = None,
        formal_plan_sha256: str | None = None,
    ) -> bool:
        """Prove the normal config journal and current revision are bound."""

        formal = formal_operation_id or operation_id
        try:
            journal = self.application.engine._read_journal(self.application.engine._journal_path(formal))
            plan = journal.get("plan")
            if (
                journal.get("operation_id") != formal
                or journal.get("kind") != "config"
                or (journal.get("status") not in {"UNKNOWN", "FINALIZATION_PENDING", "COMMITTED", "COMPLETE"}
                    and not (journal.get('status') == 'IN_PROGRESS'
                        and self.application.engine.metadata_resume_candidate(journal)))
                or not isinstance(plan, Mapping)
            ):
                return False
            if formal_plan_sha256 is not None and sha256(canonical_bytes(dict(plan))) != formal_plan_sha256:
                return False
            target_revision = plan.get("target_revision")
            if not isinstance(target_revision, str) or not target_revision.startswith(f"onboarding-{operation_id}-"):
                return False
            current = self.application.store.current()
            if current is None or current.revision not in {plan.get("base_revision"), plan.get("target_revision")}:
                return False
            revision = self.application.store.read_revision(current.revision)
            if current.revision == plan.get("target_revision"):
                return revision.source.source_commit == plan.get("source_commit") and revision.source.version_root == plan.get("version_root")
            base_revision = plan.get("base_revision")
            return isinstance(base_revision, str) and revision.revision == base_revision
        except (OSError, KeyError, TypeError, ValueError, ReleaseError):
            return False

    def root_role_evidence(self, formal_operation_id: str) -> bool:
        """Validate actual runtime roles against the formal config/source plan."""

        try:
            from .operations import OperationPlan

            journal = self.application.engine._read_journal(
                self.application.engine._journal_path(formal_operation_id)
            )
            plan_value = journal.get("plan")
            if not isinstance(plan_value, Mapping):
                return False
            plan = OperationPlan.from_value(plan_value)
            if plan.kind != "config" or plan.operation_id != formal_operation_id:
                return False
            adapter = self.application.engine.effect_adapter(plan)
            result = adapter.validate_deployment(plan, "after")
            if not hasattr(result, "status") or result.status != "PASS":
                return False
            fields = getattr(result, "fields", {})
            valid = all(
                fields.get(key) is True
                for key in (
                    "source_verified",
                    "images_verified",
                    "schema_verified",
                    "dependencies_verified",
                    "healthy",
                )
            )
            receipt = getattr(self.application.engine, "service_receipt_evidence", None)
            return valid and (not callable(receipt) or receipt(formal_operation_id))
        except (OSError, KeyError, TypeError, ValueError, ReleaseError):
            return False

    def apply(
        self,
        *,
        operation_id: str,
        generation: int,
        source_values: Path,
        candidate_catalog: Path,
        mode: str,
        phase: str = "staged-off",
        catalog_path: Path | None = None,
        before_apply: Callable[[str, Mapping[str, Any]], None] | None = None,
        before_effect: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> Mapping[str, Any]:
        del generation, mode, candidate_catalog
        application = self.application
        effect_not_issued = False
        plan_payload = None
        try:
            current = application.store.current()
            if current is None:
                return {"status": "NEEDS_ATTENTION", "reason_code": "CONFIG_FAILED"}
            if phase not in {"staged-off", "shadow-reload", "active"}:
                return {"status": "NEEDS_ATTENTION", "reason_code": "CONFIG_FAILED"}
            base = application.store.read_revision(current.revision)
            if catalog_path is None:
                catalog_path = Path(base.values["GUACAMOLE_CONNECTION_CATALOG_HOST_PATH"])
            catalog_path = Path(catalog_path)
            if catalog_path.is_symlink() or not catalog_path.is_absolute() or not catalog_path.is_file():
                return {"status": "NEEDS_ATTENTION", "reason_code": "SOURCE_CHANGED"}
            target_revision = f"onboarding-{operation_id}-{phase}"
            snapshot = Path(application.registry_root) / "onboarding" / operation_id / f"snapshot-{phase}.json"
            snapshot.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not snapshot.exists():
                values = self._bound_actual_values(base)
                values["GUACAMOLE_CONNECTION_CATALOG_HOST_PATH"] = str(catalog_path)
                payload = {
                    "version": 1,
                    "environment": application.environment,
                    "source": base.source.to_mapping(),
                    "values": values,
                    "role_values": {
                        key: value.to_mapping() if hasattr(value, "to_mapping") else value
                        for key, value in base.role_values.items()
                    },
                    "sampled_at": time.time(),
                    "pve_host_mapping": base.pve_host_mapping,
                }
                JobStore._atomic_write(snapshot, canonical_bytes(payload))
            revision_path = application.store.revisions / f"{target_revision}.json"
            if not revision_path.exists():
                application.config_import(snapshot=snapshot, revision=target_revision, registration_source=source_values)
            plan_path = snapshot.parent / f"plan-{phase}.json"
            if plan_path.exists():
                plan_payload = json.loads(plan_path.read_text(encoding="utf-8"))
            else:
                fields = (
                    "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH",
                    "APP_REGISTRATION_SOURCE_JSON",
                    "APP_REGISTRATION_ENABLED",
                    "REGISTRATION_SOURCE_PROOF_FILE",
                    "REGISTRATION_SOURCE_PROOF_SHA256",
                ) if phase == "shadow-reload" else (
                    "APP_REGISTRATION_SOURCE_JSON",
                    "APP_REGISTRATION_ENABLED",
                    "REGISTRATION_SOURCE_PROOF_FILE",
                    "REGISTRATION_SOURCE_PROOF_SHA256",
                )
                plan_payload = application.configplan(
                    base_revision=current.revision,
                    target_revision=target_revision,
                    allowed_fields=fields,
                )
                JobStore._atomic_write(plan_path, canonical_bytes(plan_payload))
            supplied_plan = {"config_plan": plan_payload["config_plan"], "operation_plan": plan_payload["operation_plan"]}
            if callable(before_apply):
                before_apply(str(plan_payload["operation_plan"]["operation_id"]), plan_payload)
            if callable(before_effect):
                def guard(actual_plan):
                    nonlocal effect_not_issued
                    # The hook authorizes the exact normal plan, under its
                    # existing high lock, rather than the producer/cache file.
                    try:
                        if canonical_bytes(actual_plan.as_dict()) != canonical_bytes(plan_payload["operation_plan"]):
                            raise OnboardingEffectUnknown("SOURCE_CHANGED")
                        before_effect(plan_payload)
                    except (OSError, KeyError, TypeError, ValueError, ReleaseError):
                        effect_not_issued = True
                        raise

                result = application.apply(supplied_plan, before_effect=guard)
            else:
                result = application.apply(supplied_plan)
            projected = self._result_mapping(result)
            projected["formal_operation_id"] = plan_payload["operation_plan"]["operation_id"]
            projected["reason_code"] = projected.get("detail", "NONE") or "NONE"
            return projected
        except (OSError, KeyError, TypeError, ValueError, ReleaseError) as exc:
            if callable(before_effect) and isinstance(plan_payload, Mapping):
                child = plan_payload.get("operation_plan", {}).get("operation_id")
                if isinstance(child, str):
                    path = application.engine._journal_path(child)
                    effect_not_issued = not path.exists() and not path.is_symlink()
            return {"status": "NEEDS_ATTENTION", "reason_code": "SOURCE_CHANGED" if effect_not_issued else getattr(exc, "code", "CONFIG_EFFECT_UNKNOWN"),
                    **({"effect_not_issued": True} if effect_not_issued else {})}

    def _bound_actual_values(self, base: Any) -> dict[str, str]:
        """Capture the current typed .env, including the controlled fact."""

        application = self.application
        source_root = Path(str(base.source.version_root))
        runtime_root = Path(application.version_root)
        if source_root.resolve() != runtime_root.resolve():
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        env_path = source_root / ".env"
        if env_path.is_symlink() or not env_path.is_file():
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        actual = parse_env(read_ordinary(env_path, private=True).decode("utf-8"), schema=DEFAULT_SCHEMA)
        capability = actual.get(CONTROLLED_CAPABILITY_KEY)
        if capability not in {"true", "false"}:
            raise OnboardingEffectUnknown("CONFIG_FAILED")
        non_controlled = dict(actual)
        non_controlled.pop(CONTROLLED_CAPABILITY_KEY, None)
        if non_controlled != dict(base.values):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        return {**non_controlled, CONTROLLED_CAPABILITY_KEY: capability}

    def activate(
        self,
        *,
        operation_id: str,
        generation: int,
        source_values: Path,
        candidate_catalog: Path,
        mode: str,
        before_apply: Callable[[str, Mapping[str, Any]], None] | None = None,
        before_effect: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> Mapping[str, Any]:
        return self.apply(
            operation_id=operation_id,
            generation=generation,
            source_values=source_values,
            candidate_catalog=candidate_catalog,
            mode=mode,
            phase="active",
            catalog_path=candidate_catalog,
            before_apply=before_apply,
            before_effect=before_effect,
        )

    def confirm(
        self,
        *,
        operation_id: str,
        generation: int,
        effect_proof: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        del generation
        application = self.application
        try:
            path = application.engine._journal_path(operation_id)
            journal = application.engine._read_journal(path)
            if journal.get("operation_id") != operation_id or journal.get("kind") != "config":
                return {"status": "NEEDS_ATTENTION", "reason_code": "CONFIRMATION_REQUIRED"}
            if (journal.get("status") not in {"UNKNOWN", "FINALIZATION_PENDING", "COMMITTED", "COMPLETE"}
                    and not (journal.get('status') == 'IN_PROGRESS'
                        and application.engine.metadata_resume_candidate(journal))):
                return {"status": "NEEDS_ATTENTION", "reason_code": "CONFIRMATION_REQUIRED"}
            required = ("caller_ended", "roles_verified", "current_verified", "effects_verified")
            if effect_proof is not None and any(effect_proof.get(key) is not True for key in required):
                return {"status": "NEEDS_ATTENTION", "reason_code": "CONFIRMATION_REQUIRED"}
            if journal.get("status") in {"UNKNOWN", "FINALIZATION_PENDING"} and journal.get("external_effects_confirmed") is not True:
                if effect_proof is None or any(effect_proof.get(key) is not True for key in required):
                    return {"status": "NEEDS_ATTENTION", "reason_code": "CONFIRMATION_REQUIRED"}
                adopter = getattr(application.engine, "adopt_config_effect_evidence", None)
                if not callable(adopter):
                    return {"status": "NEEDS_ATTENTION", "reason_code": "CONFIRMATION_REQUIRED"}
                adopter(operation_id, effect_proof)
            # The bounded seam performs only completion/CAS publication; it
            # never replays control or service actions.
            confirmer = getattr(application.engine, "confirm_config", None)
            result = confirmer(operation_id) if confirmer is not None else application.engine.resume(operation_id)
            projected = self._result_mapping(result)
            projected["formal_operation_id"] = operation_id
            projected["reason_code"] = projected.get("detail", "NONE") or "NONE"
            return projected
        except (OSError, KeyError, TypeError, ValueError, ReleaseError) as exc:
            return {"status": "NEEDS_ATTENTION", "reason_code": getattr(exc, "code", "CONFIRMATION_REQUIRED")}


class ProductionOnboardingAdapter:
    """Actual host workflow adapter.

    ``producer`` and ``config_workflow`` are injectable only to isolate
    external side effects in local tests.  The defaults import the existing
    official generator and ``c2_producer.produce``; absent runtime facts fail
    closed and never fabricate ACTIVE/Java/registration proof.
    """

    def __init__(
        self,
        *,
        runtime_root: Path,
        environment: str,
        source_commit: str,
        catalog_path: Path,
        cli: FixedDomainCli,
        reader: Any | None = None,
        provider_values: Mapping[str, Any] | None = None,
        pve_host_mapping: Mapping[str, str] | None = None,
        producer: Callable[..., Mapping[str, Any]] | None = None,
        config_workflow: Any | None = None,
        application: Any | None = None,
        asset_store: Any | None = None,
    ):
        self.asset_store = asset_store
        self.runtime_root = Path(runtime_root)
        self.environment = environment
        self.source_commit = source_commit
        self.catalog_path = Path(catalog_path)
        self.cli = cli
        self.reader = reader
        self.provider_values = dict(provider_values or {})
        self.pve_host_mapping = dict(pve_host_mapping or {})
        self.producer = producer
        self.config_workflow = config_workflow or (
            RuntimeApplicationConfigWorkflow(application=application, catalog_path=self.catalog_path)
            if application is not None
            else None
        )

    def _current_revision_values(self) -> Mapping[str, Any]:
        workflow = self.config_workflow
        application = getattr(workflow, "application", None)
        store = getattr(application, "store", None)
        current = store.current() if store is not None and callable(getattr(store, "current", None)) else None
        if current is None:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        revision = store.read_revision(current.revision)
        if (
            Path(str(revision.source.version_root)).resolve() != self.runtime_root.resolve()
            or revision.source.source_commit != self.source_commit
        ):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        if not isinstance(revision.values, Mapping):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        provider_keys = (
            "APP_PROXMOX_API_BASE_URL",
            "PROXMOX_API_TOKEN_FILE",
            "PROXMOX_CA_CERT_HOST_PATH",
            "APP_MYSQL_DATABASE",
            "APP_MYSQL_USER",
            "APP_MYSQL_VOLUME_NAME",
        )
        if set(self.provider_values) != set(provider_keys):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        bound_provider_values = {key: revision.values.get(key) for key in provider_keys}
        if (
            any(not isinstance(value, str) for value in bound_provider_values.values())
            or bound_provider_values != self.provider_values
        ):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        bound_mapping = dict(getattr(revision, "pve_host_mapping", None) or {})
        if bound_mapping != self.pve_host_mapping:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        return revision.values

    def _actual_api_environment(self, expected_values: Mapping[str, Any]) -> dict[str, str]:
        reader = self.reader
        service = getattr(reader, "service", None)
        if not callable(service):
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        row = service("api")
        labels = row.get("Config", {}).get("Labels") or {}
        if (
            labels.get("com.docker.compose.project.working_dir") != str(self.runtime_root)
            or labels.get("org.opencontainers.image.revision") != self.source_commit
        ):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        env = row.get("Config", {}).get("Env") or []
        if not isinstance(env, list):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        result: dict[str, str] = {}
        for item in env:
            if not isinstance(item, str) or "=" not in item:
                continue
            key, value = item.split("=", 1)
            result[key] = value
        expected_base_url = expected_values.get("APP_PROXMOX_API_BASE_URL")
        actual_base_url = result.get("APP_PROXMOX_API_BASE_URL")
        if (
            not isinstance(expected_base_url, str)
            or not isinstance(actual_base_url, str)
            or expected_base_url.rstrip("/") != actual_base_url.rstrip("/")
        ):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        return result

    def _trusted_policy_snapshot(self) -> dict[str, Any]:
        values = self._current_revision_values()
        enabled = _strict_bool(values.get(COMPANY_CERTIFICATE_POLICY_KEY), default=False)
        registration_enabled = _strict_bool(values.get("APP_REGISTRATION_ENABLED"), default=False)
        raw_source = values.get("APP_REGISTRATION_SOURCE_JSON")
        marker: str | None = None
        parsed = None
        if raw_source:
            try:
                parsed = _C2_SOURCE.parse_source(raw_source)
            except (ValueError, TypeError):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
        if registration_enabled:
            if parsed is None or parsed.state != "ACTIVE":
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            if any(
                item.get("certificate_policy") == "COMPANY_TEST_VM_EXCEPTION"
                for item in parsed.declared
            ) and not enabled:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            marker = parsed.marker
        actual = self._actual_api_environment(values)
        actual_policy = actual.get(COMPANY_CERTIFICATE_POLICY_KEY)
        if actual_policy is None:
            if enabled:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        elif _strict_bool(actual_policy) != enabled:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        actual_registration_enabled = actual.get("APP_REGISTRATION_ENABLED")
        actual_source = actual.get("APP_REGISTRATION_SOURCE_JSON")
        if registration_enabled:
            if actual_registration_enabled is None or not _strict_bool(actual_registration_enabled):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            try:
                actual_parsed = _C2_SOURCE.parse_source(actual_source)
            except (ValueError, TypeError):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
            if actual_parsed.state != "ACTIVE" or actual_parsed.mapping() != parsed.mapping():
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        else:
            if actual_registration_enabled is not None and _strict_bool(actual_registration_enabled):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            if actual_source:
                try:
                    actual_parsed = _C2_SOURCE.parse_source(actual_source)
                except (ValueError, TypeError):
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
                if parsed is not None and actual_parsed.mapping() != parsed.mapping():
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            elif parsed is not None:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        return {
            "certificate_policy": "COMPANY_TEST_VM_EXCEPTION" if enabled else "STRICT",
            "certificate_exception_approval": (
                CERTIFICATE_EXCEPTION_APPROVAL if enabled else None
            ),
            "company_test_rdp_certificate_exception_enabled": enabled,
            "source_version_marker": marker,
            "configuration_identity": _configuration_identity(marker, enabled),
        }

    def capability_projection(self) -> Mapping[str, Any]:
        projection = self._trusted_policy_snapshot()
        projection["available"] = True
        return projection

    def _connection_binding(self, target: Mapping[str, Any]) -> str:
        node = target.get("proxmox_node")
        vm_id = target.get("proxmox_vm_id")
        connection_id = target.get("connection_id")
        if (
            not isinstance(node, str) or not _SAFE_NODE_RE.fullmatch(node) or node in {".", ".."}
            or type(vm_id) is not int or not 0 <= vm_id <= 2**31 - 1
            or (connection_id is not None and (
                not isinstance(connection_id, str) or not _SAFE_ID_RE.fullmatch(connection_id)
            ))
        ):
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        bindings, _ = self.reader.bindings()
        matches = [
            row["guacamole_connection_id"] for row in bindings
            if row["proxmox_node"] == node and row["proxmox_vm_id"] == vm_id
        ]
        if (
            len(matches) != 1 or not isinstance(matches[0], str) or not _SAFE_ID_RE.fullmatch(matches[0])
            or (connection_id is not None and matches[0] != connection_id)
            or sum(row["guacamole_connection_id"] == matches[0] for row in bindings) != 1
        ):
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        return matches[0]

    def _connection_revision(
        self, store: JobStore, instance_id: str, target: Mapping[str, Any],
        policy: str, base: tuple[Path, str, str], source_marker: str,
        asset_version: str | None = None,
    ) -> str:
        path, digest, revision = base
        return store._hmac({
            "purpose": "rdp-connection-v1",
            **({"asset_version": asset_version} if asset_version else {}),
            "instance_id": _canonical_uuid(instance_id),
            "connection_id": target["connection_id"],
            "node": target["proxmox_node"],
            "vm_id": target["proxmox_vm_id"],
            "certificate_policy": policy,
            "source_marker": source_marker,
            "config_revision": revision,
            "catalog": str(path),
            "catalog_digest": digest,
            "source_commit": self.source_commit,
        })

    def connection_projection(
        self, target: Mapping[str, Any], store: JobStore, *, expected: str | None = None,
        base: tuple[Path, str, str] | None = None,
        trusted: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            instance_id = target["instance_id"]
            connection_id = target["connection_id"]
            if not isinstance(connection_id, str) or not _SAFE_ID_RE.fullmatch(connection_id):
                raise OnboardingEffectUnknown("TARGET_CHANGED")
            before = self._current_catalog_path()
            if base is not None and before != base:
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            if trusted is None:
                trusted = self._trusted_policy_snapshot()
            if not trusted.get("source_version_marker"):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            target = {**target, "mode": OnboardingMode.CREDENTIAL_UPDATE.value}
            policy = self._target_policy(target, trusted)["certificate_policy"]
            self._connection_binding(target)
            raw = read_ordinary(before[0], expected_uid=0 if store.require_root else None, private=True)
            loaded = self.reader.loaded_catalog()
            if not (
                isinstance(loaded, tuple) and len(loaded) == 2
                and isinstance(loaded[0], str) and re.fullmatch("[0-9a-f]{64}", loaded[0])
                and isinstance(loaded[1], Mapping) and loaded[1]
            ):
                raise OnboardingEffectUnknown("HOST_UNAVAILABLE")
            if (
                len(raw) > 2 * 1024 * 1024 or sha256(raw) != before[1]
                or loaded[0] != before[1]
                or before != self._current_catalog_path()
            ):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            asset_version = None
            if getattr(self, "asset_store", None) is not None:
                raw, asset_version = self.asset_store.effective(raw, connection_id)
            revision = self._connection_revision(
                store, instance_id, target, policy, before, trusted["source_version_marker"], asset_version
            )
            if expected is not None and not hmac.compare_digest(revision, expected):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            return {**_connection_values(raw, connection_id, policy), "revision": revision}
        except OnboardingEffectUnknown:
            raise
        except (OSError, ReleaseError, AttributeError, TypeError, ValueError, KeyError, subprocess.TimeoutExpired):
            raise OnboardingEffectUnknown("HOST_UNAVAILABLE") from None

    def network_result(self, request: Mapping[str, Any], store: JobStore) -> tuple[str, list[str]]:
        """The API never chooses the port or the approved address segment."""
        target = {**request, "instance_id": request["operation_id"]}
        verified = request["verified_peers"]
        if (not isinstance(verified, list) or len(verified) > 64
                or any(not isinstance(cid, str) or not _SAFE_ID_RE.fullmatch(cid) for cid in verified)):
            raise OnboardingSecurityError("PROTOCOL_INVALID")
        current = self._current_catalog_path()
        projected = self.connection_projection(target, store, base=current)
        try:
            candidate = ipaddress.IPv4Address(request["observed_ipv4"])
            base = ipaddress.IPv4Address(projected["hostname"])
            net = ipaddress.ip_network((base, 24), strict=False)
            if (str(candidate) != request["observed_ipv4"] or candidate not in net
                    or candidate in (net.broadcast_address, net.network_address)
                    or not any(candidate in ipaddress.ip_network(block) for block in
                               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))):
                return "ADDRESS_INVALID", []
        except (TypeError, ValueError):
            return "ADDRESS_INVALID", []
        source = _C2_SOURCE.active_source(self._current_revision_values()["APP_REGISTRATION_SOURCE_JSON"], True)
        raw = read_ordinary(current[0], expected_uid=0 if store.require_root else None, private=True)
        if sha256(raw) != current[1] or not self.asset_store:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        index = self.asset_store.index()
        peers = []
        for item in source.declared:
            cid = item["connection_id"]
            effective = self.asset_store.effective(raw, cid)[0]
            profile = _connection_values(effective, cid, item["certificate_policy"])
            if cid == target["connection_id"]:
                if profile != {k: v for k, v in projected.items() if k != "revision"}:
                    raise OnboardingEffectUnknown("SOURCE_CHANGED")
            elif profile["hostname"] == str(candidate):
                peers.append(cid)
        if current != self._current_catalog_path() or index != self.asset_store.index():
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        if sorted(peers) != verified:
            return "ADDRESS_CONFLICT", sorted(peers)
        ready = _rdp_negotiation(str(candidate), projected["port"])
        if current != self._current_catalog_path() or index != self.asset_store.index():
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        return ("READY" if ready else "RDP_NOT_READY"), []

    def _target_policy(self, operation: Mapping[str, Any], trusted: Mapping[str, Any]) -> dict[str, Any]:
        mode = operation.get("mode")
        if mode == OnboardingMode.CREATE.value:
            return dict(trusted)
        values = self._current_revision_values()
        enabled = bool(trusted["company_test_rdp_certificate_exception_enabled"])
        try:
            source = _C2_SOURCE.parse_source(values.get("APP_REGISTRATION_SOURCE_JSON"))
        except (ValueError, TypeError):
            raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
        node, vm_id, connection_id = (
            operation.get("proxmox_node"),
            operation.get("proxmox_vm_id"),
            operation.get("connection_id"),
        )
        declaration = next(
            (
                item
                for item in source.declared
                if item.get("proxmox_node") == node
                and item.get("proxmox_vm_id") == vm_id
                and item.get("connection_id") == connection_id
            ),
            None,
        )
        if declaration is None:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        policy = declaration.get("certificate_policy")
        if policy == "COMPANY_TEST_VM_EXCEPTION" and not enabled:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        if policy not in CERTIFICATE_POLICIES:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        result = dict(trusted)
        result["certificate_policy"] = policy
        result["certificate_exception_approval"] = _policy_approval(policy)
        return result

    def _current_catalog_path(self) -> tuple[Path, str, str]:
        """Read the catalog from the current committed config revision."""

        workflow = self.config_workflow
        application = getattr(workflow, "application", None)
        store = getattr(application, "store", None)
        current = store.current() if store is not None and callable(getattr(store, "current", None)) else None
        if current is None:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        revision = store.read_revision(current.revision)
        raw_path = revision.values.get("GUACAMOLE_CONNECTION_CATALOG_HOST_PATH")
        if not isinstance(raw_path, str) or not raw_path:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        path = Path(raw_path)
        if not path.is_absolute():
            path = Path(str(revision.source.version_root)) / path
        try:
            item = path.lstat()
            if path.is_symlink() or not path.is_file() or not stat.S_ISREG(item.st_mode):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            digest = sha256(path.read_bytes())
        except TimeoutError:
            raise OnboardingEffectUnknown("HOST_UNAVAILABLE") from None
        except OSError:
            raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
        return path, digest, current.revision

    def _bind_job_catalog(
        self,
        job: Mapping[str, Any],
        authorized: Mapping[str, Any],
        context: ExecutionContext,
    ) -> tuple[Path, str]:
        """Bind a new job to the fresh current catalog after the fence."""

        operation_id = str(job["operation_id"])
        existing_path = job.get("catalog_base_path")
        if existing_path is not None:
            if not isinstance(existing_path, str):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            path = Path(existing_path)
            try:
                if path.is_symlink() or not path.is_file():
                    raise OnboardingEffectUnknown("SOURCE_CHANGED")
                digest = sha256(path.read_bytes())
            except OSError:
                raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
            if digest != job.get("catalog_base_sha256"):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            return path, digest
        path, digest, revision = self._current_catalog_path()
        current_reader = getattr(self.config_workflow, "current_declarations", None)
        if callable(current_reader):
            fresh = current_reader()
            if not isinstance(fresh, list):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            new = authorized.get("new_declarations")
            if not isinstance(new, list):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            merged = {
                item.get("connection_id"): dict(item)
                for item in [*fresh, *new]
                if isinstance(item, Mapping) and item.get("connection_id")
            }
            authorized["old_declarations"] = fresh
            authorized["shadow_declarations"] = list(merged.values())
            authorized["active_declarations"] = list(merged.values())
            context.store.update_job(
                operation_id,
                old_declarations=fresh,
                shadow_declarations=list(merged.values()),
                active_declarations=list(merged.values()),
            )
        context.store.update_job(
            operation_id,
            catalog_base_path=str(path),
            catalog_base_sha256=digest,
            catalog_base_revision=revision,
            catalog_base_declarations_sha256=sha256(
                canonical_bytes(list(authorized.get("old_declarations", [])))
            ),
        )
        return path, digest

    def _job_catalog_path(self, job: Mapping[str, Any]) -> Path:
        value = job.get("catalog_base_path")
        if not isinstance(value, str):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        path = Path(value)
        try:
            if path.is_symlink() or not path.is_file():
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            if sha256(path.read_bytes()) != job.get("catalog_base_sha256"):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        except OSError:
            raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
        return path

    @staticmethod
    def _response_bytes(response: Mapping[str, Any], key: str) -> bytes:
        value = response.get(key, b"")
        return value if isinstance(value, bytes) else b""

    @staticmethod
    def _operation(response: Mapping[str, Any]) -> Mapping[str, Any]:
        value = response.get("operation")
        return value if isinstance(value, Mapping) else response

    @classmethod
    def _response_value(cls, response: Mapping[str, Any], key: str, default: Any = None) -> Any:
        if key in response:
            return response[key]
        operation = cls._operation(response)
        return operation.get(key, default)

    @classmethod
    def _response_status(cls, response: Mapping[str, Any], default: str | None = None) -> str | None:
        value = cls._response_value(response, "status", default)
        return value if isinstance(value, str) else default

    @staticmethod
    def _response_generation(response: Mapping[str, Any]) -> int | None:
        value = response.get("generation")
        if value is None and isinstance(response.get("fence"), Mapping):
            value = response["fence"].get("generation")
        if type(value) is int and value >= 0:
            return value
        return None

    def _cli(self, action: str, operation_id: str, payload: Mapping[str, Any], context: ExecutionContext, stage: str) -> dict[str, Any]:
        argv = self.cli.argv(action, operation_id)
        context.intent(stage=stage, argv=argv, effect=f"api-cli:{action}")
        try:
            response = self.cli.invoke(action, operation_id, payload)
        except OnboardingEffectUnknown as error:
            context.result(
                stage=stage,
                result={"reason_code": error.code, "caller_exit_code": getattr(error, "_exit_code", None)},
                stdout=getattr(error, "_stdout", b""),
                stderr=getattr(error, "_stderr", b""),
            )
            raise
        journal_result = dict(response)
        for key in ("_exit_code", "_caller_pid", "_caller_pid_starttime", "_caller_boot_id"):
            if key in response:
                journal_result[key[1:]] = response[key]
        context.result(
            stage=stage,
            result=journal_result,
            stdout=self._response_bytes(response, "_stdout"),
            stderr=self._response_bytes(response, "_stderr"),
        )
        return response

    def authorize_submission(
        self, operation_id: str, credentials: Mapping[str, Any], *, revision_store: JobStore | None = None
    ) -> Mapping[str, Any] | None:
        """Preflight and bind policy before the root accepts credentials.

        The normal domain ``authorize`` action remains a worker step.  This
        method never advances the API operation; it independently reads the
        trusted current revision and actual API source/env so the root job has
        an immutable policy snapshot before its credential ACK.
        """

        try:
            validated = validate_credentials(dict(credentials))
        except (ReleaseError, TypeError, ValueError):
            raise OnboardingEffectUnknown("INVALID_INPUT") from None
        preflight_input: dict[str, Any] = {"preflight": True}
        if "revision" in validated:
            preflight_input["connection_revision"] = validated["revision"]
        response = self.cli.invoke("authorize", operation_id, preflight_input)
        try:
            self._check_reply(response, operation_id)
        except OnboardingEffectUnknown:
            if "revision" in validated:
                raise OnboardingEffectUnknown("PROTOCOL_INVALID") from None
            raise
        operation = response.get("operation")
        preflight = response.get("preflight")
        if not isinstance(operation, Mapping) or not isinstance(preflight, Mapping):
            raise OnboardingEffectUnknown("PROTOCOL_INVALID")
        required_preflight = {"operation_id", "actor_active", "mode", "reservation", "fresh_target"}
        allowed_preflight = required_preflight | {
            "certificate_policy",
            "certificate_exception_approval",
            "company_test_rdp_certificate_exception_enabled",
            "source_version_marker",
            "configuration_identity",
            "operation_id",
            "actor_user_id",
            "proxmox_node",
            "proxmox_vm_id",
            "connection_id",
            "authorization",
        }
        if not required_preflight <= set(preflight) or not set(preflight) <= allowed_preflight:
            raise OnboardingEffectUnknown("PROTOCOL_INVALID")
        if "revision" in validated and (
            preflight.get("operation_id") != operation_id
            or preflight.get("mode") != OnboardingMode.CREDENTIAL_UPDATE.value
            or operation.get("mode") != preflight.get("mode")
            or any(type(preflight[field]) is not bool for field in ("actor_active", "reservation", "fresh_target"))
            or operation.get("status") in TERMINAL_STATUSES
            or not isinstance(operation.get("connection_id"), str)
            or not isinstance(operation.get("instance_id"), str)
        ):
            raise OnboardingEffectUnknown("PROTOCOL_INVALID")
        mode = preflight.get("mode")
        if (
            preflight.get("operation_id") != operation_id
            or preflight.get("actor_active") is not True
            or preflight.get("reservation") is not True
            or preflight.get("fresh_target") is not True
            or mode not in {OnboardingMode.CREATE.value, OnboardingMode.CREDENTIAL_UPDATE.value}
            or operation.get("mode") != mode
            or operation.get("id") != operation_id
            or operation.get("status") in TERMINAL_STATUSES
        ):
            raise OnboardingEffectUnknown("ACTOR_NOT_AUTHORIZED" if preflight.get("actor_active") is not True else "TARGET_CHANGED")
        if _public_credentials_shape(validated) != mode:
            raise OnboardingEffectUnknown("INVALID_INPUT")
        if mode == "CREDENTIAL_UPDATE" and "revision" not in validated and getattr(self, "asset_store", None):
            from .asset_store import identity
            if identity(operation.get("connection_id")) in self.asset_store.index():
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        if "revision" in validated and revision_store is None:
            raise OnboardingEffectUnknown("HOST_UNAVAILABLE")
        if not hasattr(self, "config_workflow") or self.config_workflow is None:
            # Source-only unit fixtures predate the policy seam.  Their
            # original preflight contract remains valid and no policy is
            # persisted without an independent runtime authority.
            if "revision" in validated:
                raise OnboardingEffectUnknown("HOST_UNAVAILABLE")
            return None
        try:
            trusted = self._trusted_policy_snapshot()
        except OnboardingSecurityError as error:
            if "revision" in validated and error.code != "HOST_SOURCE_MISMATCH":
                raise OnboardingEffectUnknown("HOST_UNAVAILABLE") from None
            raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
        if "revision" in validated:
            self.connection_projection(
                operation, revision_store, expected=validated["revision"], trusted=trusted
            )
        expected = self._target_policy(operation, trusted)
        optional = {
            key: preflight[key]
            for key in allowed_preflight - required_preflight
            if key in preflight
        }
        nested_authorization = optional.pop("authorization", None)
        if isinstance(nested_authorization, Mapping):
            optional.update(dict(nested_authorization))
        if optional:
            observed = _freeze_policy_fields(
                {
                    **trusted,
                    **optional,
                }
            )
            if observed != _freeze_policy_fields(expected):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        return {"authorization": _acceptance_fields(expected)}

    @staticmethod
    def _check_reply(response: Mapping[str, Any], operation_id: str, generation: int | None = None) -> None:
        operation = response.get("operation")
        if not isinstance(operation, Mapping):
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        response_operation_id = operation.get("id")
        top_level_operation_id = response.get("operation_id")
        if response_operation_id != operation_id or (
            top_level_operation_id is not None and top_level_operation_id != operation_id
        ):
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        if generation is not None:
            top_level_generation = response.get("generation")
            fence = response.get("fence")
            fence_generation = fence.get("generation") if isinstance(fence, Mapping) else None
            observed = [value for value in (top_level_generation, fence_generation) if value is not None]
            if not observed or any(type(value) is not int or value != generation for value in observed):
                raise OnboardingEffectUnknown("TARGET_CHANGED")

    def _verify_java_active(self, job: Mapping[str, Any]) -> bool:
        """Require the real Java consumer to report the exact candidate digest."""

        candidate_value = job.get("candidate_catalog")
        if not isinstance(candidate_value, str):
            return False
        return self._verify_loaded_catalog(Path(candidate_value))

    def _verify_loaded_catalog(self, expected_path: Path) -> bool:
        if self.reader is None or expected_path.is_symlink() or not expected_path.is_file():
            return False
        expected = sha256(expected_path.read_bytes())
        try:
            loaded = self.reader.loaded_catalog()
        except (OSError, ReleaseError, ValueError, TypeError):
            return False
        if not isinstance(loaded, tuple) or len(loaded) != 2:
            return False
        digest, identity = loaded
        return digest == expected and isinstance(identity, Mapping) and bool(identity)

    @staticmethod
    def _source_marker(values_path: Path) -> str | None:
        try:
            values = json.loads(values_path.read_text(encoding="utf-8"))
            raw = values.get("APP_REGISTRATION_SOURCE_JSON")
            source = json.loads(raw) if isinstance(raw, str) else None
            marker = source.get("source_version_marker") if isinstance(source, Mapping) else None
            return marker if isinstance(marker, str) and _UUID_RE.fullmatch(marker) else None
        except (OSError, UnicodeError, ValueError, TypeError):
            return None

    @staticmethod
    def _declarations(authorized: Mapping[str, Any], *names: str) -> Any:
        for name in names:
            value = authorized.get(name)
            if isinstance(value, list):
                return value
        return authorized.get("declarations")

    def _resume_authorized(self, job: Mapping[str, Any]) -> dict[str, Any]:
        connection_id = job.get("connection_id")
        if not isinstance(connection_id, str):
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        declarations = job.get("new_declarations")
        target = next(
            (dict(item) for item in declarations or () if isinstance(item, Mapping) and item.get("connection_id") == connection_id),
            {"connection_id": connection_id, "certificate_policy": "STRICT"},
        )
        return {
            "mode": job.get("mode"),
            "target": target,
            "old_declarations": job.get("old_declarations", []),
            "new_declarations": job.get("new_declarations", []),
            "shadow_declarations": job.get("shadow_declarations", []),
            "active_declarations": job.get("active_declarations", []),
        }

    @staticmethod
    def _job_file(job: Mapping[str, Any], value: Any) -> Path | None:
        if not isinstance(value, str):
            return None
        path = Path(value)
        job_dir = Path(str(job.get("job_dir", "")))
        try:
            if path.is_symlink() or not path.is_file() or job_dir.resolve() not in path.resolve().parents:
                return None
        except OSError:
            return None
        return path

    def _resume_candidate(self, job: Mapping[str, Any]) -> Path:
        candidate = self._job_file(job, job.get("candidate_catalog"))
        if candidate is None:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        self._job_catalog_path(job)
        return candidate

    def _approval_for_resume(
        self,
        job: Mapping[str, Any],
        context: ExecutionContext,
        phase: str,
        declarations: list[dict[str, Any]],
    ) -> Path:
        expected = canonical_bytes({"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": declarations})
        field = f"{phase}_approval_path"
        path = self._job_file(job, job.get(field))
        if path is not None:
            if path.read_bytes() != expected:
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            return path
        path = Path(str(job["job_dir"])) / f"approval-{phase}.json"
        JobStore._atomic_write(path, expected)
        context.store.update_job(str(job["operation_id"]), **{field: str(path)})
        return path

    def _phase_output(
        self,
        job: Mapping[str, Any],
        context: ExecutionContext,
        phase: str,
        candidate: Path,
        approval: Path,
        authorized: Mapping[str, Any],
        state: str,
    ) -> Path:
        field = f"{phase}_output_path"
        expected_directory = Path(str(job["job_dir"])) / ("producer-" + phase.replace("_", "-"))
        output = self._job_file(job, job.get(field))
        if output is None:
            stage = OnboardingStage.ACTIVATING.value if phase == "active" else OnboardingStage.STAGING.value
            for row in reversed(context.store.journal(str(job["operation_id"]))):
                if row.get("event") != "RESULT" or row.get("stage") != stage:
                    continue
                result = row.get("result")
                if isinstance(result, Mapping):
                    candidate_output = self._job_file(job, result.get("output_path"))
                    if candidate_output is not None and candidate_output.parent == expected_directory:
                        output = candidate_output
                        break
        if output is not None:
            context.store.update_job(str(job["operation_id"]), **{field: str(output)})
            return output
        output = expected_directory
        context.intent(
            stage=OnboardingStage.ACTIVATING.value if phase == "active" else OnboardingStage.STAGING.value,
            argv=["registration-source", "produce", state, phase],
            effect="official-c2-producer",
        )
        result = self._produce_state(job=job, candidate=candidate, approval=approval, output=output, authorized=authorized, state=state)
        context.result(stage=OnboardingStage.ACTIVATING.value if phase == "active" else OnboardingStage.STAGING.value, result=result)
        created = self._job_file(job, result.get("output_path") if isinstance(result, Mapping) else None)
        if created is None:
            raise OnboardingEffectUnknown("CONFIG_FAILED")
        context.store.update_job(str(job["operation_id"]), **{field: str(created)})
        return created

    def _apply_resume_phase(
        self,
        job: Mapping[str, Any],
        context: ExecutionContext,
        generation: int,
        phase: str,
        source_values: Path,
        candidate_catalog: Path,
        mode: str,
    ) -> Mapping[str, Any]:
        if self.config_workflow is None:
            raise OnboardingEffectUnknown("CONFIG_FAILED")
        context.intent(
            stage=OnboardingStage.ACTIVATING.value if phase == "active" else OnboardingStage.APPLYING_CATALOG.value,
            argv=["config", "import-plan-apply", phase],
            effect="normal-config-import-plan-apply",
        )
        result = self.config_workflow.apply(
            operation_id=str(job["operation_id"]),
            generation=generation,
            source_values=source_values,
            candidate_catalog=candidate_catalog,
            mode=mode,
            phase=phase,
            catalog_path=candidate_catalog,
            before_apply=lambda child, plan: self._bind_formal_operation(context, str(job["operation_id"]), phase, child, plan),
            before_effect=lambda plan: self._authorize_config_effect(context, str(job["operation_id"]), phase, plan),
        )
        context.result(stage=OnboardingStage.ACTIVATING.value if phase == "active" else OnboardingStage.APPLYING_CATALOG.value, result=result if isinstance(result, Mapping) else {})
        self._remember_config_issue(context, str(job["operation_id"]), phase, result)
        return result

    def _remember_config_issue(self, context: ExecutionContext, operation_id: str, phase: str, result: Any) -> None:
        if isinstance(result, Mapping) and result.get("effect_not_issued") is True:
            context.store.update_job(operation_id, confirm_resume_stage=OnboardingStage.STAGING.value)
        elif isinstance(result, Mapping):
            fresh = context.store.load_job(operation_id)
            child = fresh.get("config_phase_bindings", {}).get(phase, {}).get("operation_id")
            application = getattr(self.config_workflow, "application", None)
            if isinstance(child, str) and application is not None and application.engine._journal_path(child).is_file():
                # Once this exact child is claimed, any lost reply must use
                # its confirm-only path, not the former unissued retry hint.
                context.store.update_job(operation_id, confirm_resume_stage=None)

    @staticmethod
    def _config_failure(applied: Any, stage: str) -> AdapterResult:
        code = applied.get("reason_code") if isinstance(applied, Mapping) else None
        return AdapterResult("NEEDS_ATTENTION", stage, code if code in REASON_CODES else "CONFIG_EFFECT_UNKNOWN")

    def _claim_db_registration(self, job: Mapping[str, Any], generation: int, response: Mapping[str, Any], context: ExecutionContext) -> str | None:
        """Adopt only the original DB result, including a lost complete ACK."""

        operation_id = str(job["operation_id"])
        self._check_reply(response, operation_id)
        operation = self._operation(response)
        status, stage = operation.get("status"), operation.get("stage")
        if (status, stage) not in {("REGISTERING", "REGISTERED"), ("COMPLETED", "COMPLETED")}:
            if operation.get("result_instance_id") is not None:
                raise OnboardingEffectUnknown("REGISTRATION_CONFLICT")
            return None
        witness = response.get("registration_result")
        result_id = operation.get("result_instance_id")
        target = [item for item in job.get("new_declarations", ()) if isinstance(item, Mapping) and item.get("connection_id") == job.get("connection_id")]
        if (
            not isinstance(witness, Mapping)
            or witness.get("source") != "DB_REGISTRATION_RESULT_V1"
            or witness.get("operation_id") != operation_id
            or not isinstance(result_id, str) or not _UUID_RE.fullmatch(result_id)
            or witness.get("result_instance_id") != result_id
            or not isinstance(witness.get("source_version_marker"), str)
            or not _UUID_RE.fullmatch(witness["source_version_marker"])
            or (job.get("result_instance_id") is not None and job["result_instance_id"] != result_id)
            or len(target) != 1
            or any(witness.get(key) != target[0].get(key) for key in ("proxmox_node", "proxmox_vm_id", "connection_id"))
            or witness.get("source_version_marker")
            != job.get("current_source_version_marker", job.get("source_version_marker"))
        ):
            raise OnboardingEffectUnknown("REGISTRATION_CONFLICT")
        if status == "REGISTERING":
            self._check_reply(response, operation_id, generation)
            fence = response.get("fence")
            if not isinstance(fence, Mapping) or fence.get("holder_operation_id") != operation_id or fence.get("phase") != "REGISTERING":
                raise OnboardingEffectUnknown("TARGET_CHANGED")
            proof = self._root_inspect_payload(job, generation, effect_phase="active")
            if any(proof.get(key) is not True for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")) or not self._verify_java_active(job):
                raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
        elif not self._caller_ended(job, "active"):
            # The DB already closed this operation. Only claim that result;
            # its former fence may now belong to a different operation.
            raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
        context.store.update_job(operation_id, registered_generation=generation, result_instance_id=result_id)
        return str(status)

    def _recover_db_registration(self, job: Mapping[str, Any], generation: int, context: ExecutionContext) -> AdapterResult | None:
        response = self._cli("inspect", str(job["operation_id"]), {}, context, OnboardingStage.ENDING_MAINTENANCE.value)
        status = self._claim_db_registration(job, generation, response, context)
        if status is None:
            return None
        return self._finish_registered_cleanup(context.store.load_job(str(job["operation_id"])), generation, context, receipt=response)

    def _finish_registration(self, job: Mapping[str, Any], generation: int, context: ExecutionContext) -> AdapterResult:
        operation_id = str(job["operation_id"])
        if (
            type(job.get("registered_generation")) is int
            and job.get("registered_generation") == generation
            and isinstance(job.get("result_instance_id"), str)
        ):
            return self._finish_registered_cleanup(job, generation, context)
        inspect = self._cli("inspect", operation_id, self._root_inspect_payload(job, generation, effect_phase="active"), context, OnboardingStage.VERIFYING_JAVA.value)
        if self._claim_db_registration(job, generation, inspect, context) is not None:
            return self._finish_registered_cleanup(context.store.load_job(operation_id), generation, context, receipt=inspect)
        self._check_reply(inspect, operation_id, generation)
        if any(self._response_value(inspect, key) is not True for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        if self._response_status(inspect) not in {"APPLYING", "REGISTERING", "COMPLETED"} or not self._verify_java_active(job):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.VERIFYING_JAVA.value, "JAVA_LOAD_UNCONFIRMED")
        self._report(operation_id, generation, status=OnboardingStatus.REGISTERING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", context=context)
        complete_payload = {"generation": generation}
        for key in ("connection_id", "vm_name"):
            if key in job:
                complete_payload[key] = job[key]
        current_marker = job.get("current_source_version_marker", job.get("source_version_marker"))
        if current_marker is not None:
            complete_payload["source_version_marker"] = current_marker
        complete = self._cli("complete", operation_id, complete_payload, context, OnboardingStage.REGISTERED.value)
        self._check_reply(complete, operation_id, generation)
        if self._response_status(complete) not in {"REGISTERING", "COMPLETED", "PASS", "REGISTERED"}:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.REGISTERED.value, "REGISTRATION_CONFLICT")
        result_instance_id = self._response_value(complete, "result_instance_id")
        if not isinstance(result_instance_id, str) or not result_instance_id:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.REGISTERED.value, "REGISTRATION_CONFLICT")
        context.store.update_job(
            operation_id,
            result_instance_id=result_instance_id,
            registered_generation=generation,
        )
        self._report(operation_id, generation, status=OnboardingStatus.REGISTERING.value, stage=OnboardingStage.REGISTERED.value, reason_code="NONE", context=context)
        ending = self._cli("end-maintenance", operation_id, {"generation": generation}, context, OnboardingStage.ENDING_MAINTENANCE.value)
        self._check_reply(ending, operation_id, generation)
        if self._response_status(ending) not in {"COMPLETED", "PASS", "REGISTERED"}:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.ENDING_MAINTENANCE.value, "CONFIG_EFFECT_UNKNOWN")
        return AdapterResult("PASS", OnboardingStage.COMPLETED.value, fields={"generation": generation, "result_instance_id": self._response_value(complete, "result_instance_id")}, clear_credentials=self._response_value(ending, "credentials_released") is True)

    def _finish_registered_cleanup(
        self, job: Mapping[str, Any], generation: int, context: ExecutionContext,
        *, receipt: Mapping[str, Any] | None = None,
    ) -> AdapterResult:
        """Release an already registered result without report/complete replay."""

        operation_id = str(job["operation_id"])
        inspect = receipt if receipt is not None else self._cli(
            "inspect",
            operation_id,
            {},
            context,
            OnboardingStage.ENDING_MAINTENANCE.value,
        )
        claimed = self._claim_db_registration(job, generation, inspect, context)
        if claimed is None:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.ENDING_MAINTENANCE.value, "CONFIRMATION_REQUIRED")
        if claimed == "COMPLETED":
            return AdapterResult("PASS", OnboardingStage.COMPLETED.value, fields={"generation": generation, "result_instance_id": job["result_instance_id"]}, clear_credentials=True)
        ending = self._cli(
            "end-maintenance",
            operation_id,
            {"generation": generation, "result_instance_id": job["result_instance_id"]},
            context,
            OnboardingStage.ENDING_MAINTENANCE.value,
        )
        self._check_reply(ending, operation_id, generation)
        if self._response_status(ending) not in {"COMPLETED", "PASS", "REGISTERED"}:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.ENDING_MAINTENANCE.value, "CONFIG_EFFECT_UNKNOWN")
        return AdapterResult(
            "PASS",
            OnboardingStage.COMPLETED.value,
            fields={"generation": generation, "result_instance_id": job["result_instance_id"]},
            clear_credentials=self._response_value(ending, "credentials_released") is True,
        )

    def _continue_active(self, job: Mapping[str, Any], generation: int, context: ExecutionContext, *, run_config: bool) -> AdapterResult:
        candidate = self._resume_candidate(job)
        authorized = self._resume_authorized(job)
        active_declarations = job.get("active_declarations")
        if not isinstance(active_declarations, list):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        approval = self._approval_for_resume(job, context, "active", active_declarations)
        output = self._phase_output(job, context, "active", candidate, approval, authorized, "ACTIVE")
        operation_id = str(job["operation_id"])
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.ACTIVATING.value, reason_code="NONE", generation=generation, host_phase="active")
        self._report(operation_id, generation, status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.ACTIVATING.value, reason_code="NONE", context=context)
        if run_config:
            applied = self._apply_resume_phase(job, context, generation, "active", output, candidate, str(authorized.get("mode")))
            if not isinstance(applied, Mapping) or applied.get("status") not in {"COMMITTED", "PASS", "SUCCESS"}:
                return self._config_failure(applied, OnboardingStage.ACTIVATING.value)
        fresh = context.store.load_job(operation_id)
        if isinstance(fresh.get("active_formal_operation_id"), str):
            pass
        context.store.update_job(
            operation_id,
            current_source_version_marker=self._source_marker(output)
            or fresh.get("current_source_version_marker", fresh.get("source_version_marker")),
        )
        context.transition(status=OnboardingStatus.REGISTERING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", generation=generation, host_phase="active")
        self._report(operation_id, generation, status=OnboardingStatus.REGISTERING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", context=context)
        return self._finish_registration(context.store.load_job(operation_id), generation, context)

    def _continue_shadow(self, job: Mapping[str, Any], generation: int, context: ExecutionContext, *, run_config: bool) -> AdapterResult:
        candidate = self._resume_candidate(job)
        authorized = self._resume_authorized(job)
        declarations = job.get("shadow_declarations")
        if not isinstance(declarations, list):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        approval = self._approval_for_resume(job, context, "shadow", declarations)
        output = self._phase_output(job, context, "shadow", candidate, approval, authorized, "STAGED")
        operation_id = str(job["operation_id"])
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.STAGING.value, reason_code="NONE", generation=generation, host_phase="shadow-reload")
        self._report(operation_id, generation, status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.STAGING.value, reason_code="NONE", context=context)
        if run_config:
            context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.APPLYING_CATALOG.value, reason_code="NONE", generation=generation, host_phase="shadow-reload")
            applied = self._apply_resume_phase(job, context, generation, "shadow-reload", output, candidate, str(authorized.get("mode")))
            if not isinstance(applied, Mapping) or applied.get("status") not in {"COMMITTED", "PASS", "SUCCESS"}:
                return self._config_failure(applied, OnboardingStage.APPLYING_CATALOG.value)
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", generation=generation, host_phase="shadow-reload")
        self._report(operation_id, generation, status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", context=context)
        inspect = self._cli("inspect", operation_id, {}, context, OnboardingStage.VERIFYING_JAVA.value)
        self._check_reply(inspect, operation_id, generation)
        if self._response_status(inspect) not in {"APPLYING", "REGISTERING", "COMPLETED"} or not self._verify_loaded_catalog(candidate):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.VERIFYING_JAVA.value, "JAVA_LOAD_UNCONFIRMED")
        return self._continue_active(context.store.load_job(operation_id), generation, context, run_config=True)

    def _continue_staged(self, job: Mapping[str, Any], generation: int, context: ExecutionContext) -> AdapterResult:
        self._resume_candidate(job)
        authorized = self._resume_authorized(job)
        declarations = job.get("old_declarations")
        if not isinstance(declarations, list):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        approval = self._approval_for_resume(job, context, "staged_off", declarations)
        base_catalog = self._job_catalog_path(job)
        output = self._phase_output(job, context, "staged_off", base_catalog, approval, authorized, "STAGED")
        operation_id = str(job["operation_id"])
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.STAGING.value, reason_code="NONE", generation=generation, host_phase="staged-off")
        self._report(operation_id, generation, status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.STAGING.value, reason_code="NONE", context=context)
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.APPLYING_CATALOG.value, reason_code="NONE", generation=generation, host_phase="staged-off")
        applied = self._apply_resume_phase(job, context, generation, "staged-off", output, base_catalog, str(authorized.get("mode")))
        if not isinstance(applied, Mapping) or applied.get("status") not in {"COMMITTED", "PASS", "SUCCESS"}:
            return self._config_failure(applied, OnboardingStage.APPLYING_CATALOG.value)
        return self._continue_shadow(context.store.load_job(operation_id), generation, context, run_config=True)

    def _resume_tail(self, job: Mapping[str, Any], context: ExecutionContext) -> AdapterResult | None:
        """Resume one durable phase, confirming only its original child."""

        stage = str(job.get("stage", ""))
        phase = job.get("host_phase")
        if phase not in {"staged-off", "shadow-reload", "active"}:
            return None
        allowed = {
            OnboardingStage.STAGING.value,
            OnboardingStage.APPLYING_CATALOG.value,
            OnboardingStage.VERIFYING_JAVA.value,
            OnboardingStage.ACTIVATING.value,
            OnboardingStage.REGISTERING.value,
            OnboardingStage.ENDING_MAINTENANCE.value,
        }
        if stage not in allowed:
            return None
        generation = job.get("generation")
        if type(generation) is not int or generation < 0 or self.config_workflow is None:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        if stage == OnboardingStage.STAGING.value:
            if phase == "staged-off":
                return self._continue_staged(job, generation, context)
            if phase == "shadow-reload":
                return self._continue_shadow(job, generation, context, run_config=True)
            return self._continue_active(job, generation, context, run_config=True)
        formal_operation_id = str(job.get("active_formal_operation_id") or job.get("formal_operation_id") or "")
        if not formal_operation_id:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        preinspect = self._cli("inspect", str(job["operation_id"]), self._root_inspect_payload(job, generation, effect_phase=str(phase)), context, OnboardingStage.NEEDS_ATTENTION.value)
        if phase == "active" and self._claim_db_registration(job, generation, preinspect, context) is not None:
            return self._finish_registered_cleanup(context.store.load_job(str(job["operation_id"])), generation, context, receipt=preinspect)
        self._check_reply(preinspect, str(job["operation_id"]), generation)
        if any(self._response_value(preinspect, key) is not True for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        context.intent(stage=stage, argv=["config", "confirm", "<original-operation>"], effect="confirm-only")
        confirmed = self.config_workflow.confirm(
            operation_id=formal_operation_id,
            generation=generation,
            effect_proof=preinspect,
        )
        context.result(stage=stage, result=confirmed if isinstance(confirmed, Mapping) else {})
        if not isinstance(confirmed, Mapping) or confirmed.get("status") not in {"COMMITTED", "PASS", "SUCCESS"}:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIG_EFFECT_UNKNOWN")
        fresh = context.store.load_job(str(job["operation_id"]))
        if phase == "staged-off":
            return self._continue_shadow(fresh, generation, context, run_config=True)
        if phase == "shadow-reload":
            if not self._verify_loaded_catalog(self._resume_candidate(fresh)):
                return AdapterResult("NEEDS_ATTENTION", OnboardingStage.VERIFYING_JAVA.value, "JAVA_LOAD_UNCONFIRMED")
            return self._continue_active(fresh, generation, context, run_config=True)
        if not self._verify_loaded_catalog(self._resume_candidate(fresh)):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.VERIFYING_JAVA.value, "JAVA_LOAD_UNCONFIRMED")
        if fresh.get("registered_generation") == generation and isinstance(fresh.get("result_instance_id"), str):
            return self._finish_registration(fresh, generation, context)
        # The ACTIVE child is proven complete; recover its immutable producer
        # output/marker and publish domain progress, without issuing config.
        return self._continue_active(fresh, generation, context, run_config=False)
    def _authorized(self, operation_id: str, context: ExecutionContext) -> dict[str, Any]:
        job = context.store.load_job(operation_id)
        authorize_payload: dict[str, Any] = {}
        frozen = _freeze_policy_fields(job) if "certificate_policy" in job else {}
        if frozen:
            authorize_payload["acceptance"] = frozen
        response = self._cli(
            "authorize", operation_id, authorize_payload, context, OnboardingStage.PREPARING.value
        )
        self._check_reply(response, operation_id)
        operation = self._operation(response)
        mode = self._response_value(response, "mode")
        if mode not in {OnboardingMode.CREATE.value, OnboardingMode.CREDENTIAL_UPDATE.value}:
            raise OnboardingEffectUnknown("ACTOR_NOT_AUTHORIZED")
        normalized = dict(response)
        normalized.update({key: value for key, value in operation.items() if key not in normalized})
        authorization = response.get("authorization")
        if frozen:
            if not isinstance(authorization, Mapping) or _freeze_policy_fields(authorization) != frozen:
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        old_declarations = normalized.get("old_declarations")
        new_declarations = normalized.get("new_declarations")
        shadow_declarations = normalized.get("shadow_declarations")
        active_declarations = normalized.get("active_declarations")
        current_reader = getattr(self.config_workflow, "current_declarations", None)
        if callable(current_reader):
            old_declarations = current_reader()
        all_declarations = normalized.get("declarations")
        target = normalized.get("target") if isinstance(normalized.get("target"), Mapping) else normalized
        target_tuple = (target.get("proxmox_node"), target.get("proxmox_vm_id"), target.get("connection_id"))
        if isinstance(all_declarations, list):
            selected = [item for item in all_declarations if isinstance(item, Mapping) and (item.get("proxmox_node"), item.get("proxmox_vm_id"), item.get("connection_id")) == target_tuple]
            if selected:
                new_declarations = selected
        if not isinstance(normalized.get("target"), Mapping) and isinstance(new_declarations, list):
            connection_id = normalized.get("connection_id", operation.get("connection_id"))
            selected_target = next(
                (
                    dict(item)
                    for item in new_declarations
                    if isinstance(item, Mapping) and item.get("connection_id") == connection_id
                ),
                None,
            )
            if selected_target is not None:
                normalized["target"] = selected_target
        if isinstance(old_declarations, list) and isinstance(new_declarations, list):
            merged = {item.get("connection_id"): dict(item) for item in [*old_declarations, *new_declarations] if isinstance(item, Mapping) and item.get("connection_id")}
            shadow_declarations = list(merged.values())
            active_declarations = list(shadow_declarations)
        if not all(isinstance(value, list) for value in (old_declarations, new_declarations, shadow_declarations, active_declarations)):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        target_declaration = next(
            (
                item
                for item in new_declarations
                if isinstance(item, Mapping)
                and item.get("connection_id") == normalized.get("connection_id", operation.get("connection_id"))
            ),
            None,
        )
        if frozen:
            if not isinstance(target_declaration, Mapping) or target_declaration.get("certificate_policy") != frozen["certificate_policy"]:
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            if frozen["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION":
                effect_started = (
                    type(job.get("generation")) is int
                    or job.get("host_phase") in {"staged-off", "shadow-reload", "active"}
                )
                if not effect_started:
                    try:
                        current = self._trusted_policy_snapshot()
                    except (OSError, ReleaseError, TypeError, ValueError, KeyError):
                        raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
                    if _freeze_policy_fields(current) != frozen:
                        raise OnboardingEffectUnknown("SOURCE_CHANGED")
        normalized.update({"old_declarations": old_declarations, "new_declarations": new_declarations, "shadow_declarations": shadow_declarations, "active_declarations": active_declarations})
        context.store.update_job(operation_id, mode=mode, old_declarations=old_declarations, new_declarations=new_declarations, shadow_declarations=shadow_declarations, active_declarations=active_declarations)
        return normalized

    def _root_inspect_payload(self, job: Mapping[str, Any], generation: int, *, effect_phase: str = "active") -> dict[str, Any]:
        formal = str(job.get("active_formal_operation_id") or job.get("formal_operation_id") or "")
        evidence = getattr(self.config_workflow, "current_config_evidence", None)
        current_verified = bool(
            callable(evidence)
            and evidence(
                str(job["operation_id"]),
                formal_operation_id=formal or None,
                formal_plan_sha256=job.get("formal_plan_sha256"),
            )
        )
        role_reader = getattr(self.config_workflow, "root_role_evidence", None)
        roles_verified = bool(callable(role_reader) and formal and role_reader(formal))
        expected_catalog = (
            Path(str(job.get("catalog_base_path", "")))
            if effect_phase == "staged-off"
            else Path(str(job.get("candidate_catalog", "")))
        )
        effects_verified = self._verify_loaded_catalog(expected_catalog)
        return {
            "evidence_source": "ROOT_CONFIG_JOURNAL_V1",
            "evidence_operation_id": str(job["operation_id"]),
            "evidence_generation": generation,
            "caller_ended": self._caller_ended(job, effect_phase),
            "roles_verified": roles_verified,
            "current_verified": current_verified,
            "effects_verified": effects_verified,
            "old_declarations": job.get("old_declarations", []),
            "new_declarations": job.get("new_declarations", []),
            "shadow_declarations": job.get("shadow_declarations", []),
            "active_declarations": job.get("active_declarations", []),
        }

    def _report(self, operation_id: str, generation: int, *, status: str, stage: str, reason_code: str, context: ExecutionContext) -> None:
        job = context.store.load_job(operation_id)
        response = self._cli(
            "report",
            operation_id,
            {
                "sequence": int(job.get("sequence", 0)),
                "status": status,
                "stage": stage,
                "reason_code": reason_code,
                "credentials_received": True,
            },
            context,
            stage,
        )
        self._check_reply(response, operation_id)
        if response.get("accepted") is False or self._response_status(response) in {"FAILED", "NEEDS_ATTENTION"}:
            raise OnboardingEffectUnknown(reason_code if reason_code in REASON_CODES else "CONFIG_EFFECT_UNKNOWN")

    def _caller_ended(self, job: Mapping[str, Any], effect_phase: str) -> bool:
        """Prove a bounded call returned from its own durable raw receipt."""

        formal = job.get("active_formal_operation_id") or job.get("formal_operation_id")
        if not isinstance(formal, str) or not _UUID_RE.fullmatch(formal):
            return False
        # A config child may have COMMITTED before the outer worker lost its
        # return frame. The native engine receipt is then authoritative.
        application = getattr(self.config_workflow, "application", None)
        engine = getattr(application, "engine", None)
        projection = getattr(engine, "service_receipt_projection", None)
        if callable(projection):
            try:
                native = projection(formal)
                if native.get("valid") is True and native.get("caller_ended") is True and isinstance(native.get("receipts"), list) and native["receipts"]:
                    return True
            except (OSError, TypeError, ValueError, ReleaseError):
                pass
        job_dir = Path(str(job.get("job_dir", "")))
        journal_path = job_dir / "journal.jsonl"
        try:
            rows = [
                parse_json_frame(line)
                for line in journal_path.read_bytes().splitlines(keepends=True)
            ]
        except (OSError, ReleaseError):
            return False
        intents = {
            row.get("call_id"): row
            for row in rows
            if row.get("event") == "INTENT" and isinstance(row.get("call_id"), str)
        }
        stages = {
            "staged-off": {OnboardingStage.STAGING.value, OnboardingStage.APPLYING_CATALOG.value},
            "shadow-reload": {
                OnboardingStage.STAGING.value,
                OnboardingStage.APPLYING_CATALOG.value,
                OnboardingStage.VERIFYING_JAVA.value,
            },
            "active": {
                OnboardingStage.ACTIVATING.value,
                OnboardingStage.VERIFYING_JAVA.value,
                OnboardingStage.REGISTERED.value,
                OnboardingStage.ENDING_MAINTENANCE.value,
            },
        }.get(effect_phase, set())
        for row in reversed(rows):
            if (
                row.get("event") != "RESULT"
                or row.get("stage") not in stages
                or row.get("call_id") not in intents
                or type(row.get("completed_monotonic_ns")) is not int
                or row.get("completed_monotonic_ns") <= intents[row.get("call_id")].get("start_monotonic_ns", -1)
            ):
                continue
            intent = intents[row.get("call_id")]
            if (
                intent.get("pid_starttime") is None
                or not isinstance(intent.get("boot_id"), str)
                or not _UUID_RE.fullmatch(intent.get("boot_id", ""))
            ):
                continue
            if (
                row.get("caller_pid") is not None
                and row.get("caller_pid") != intent.get("pid")
            ):
                continue
            result_value = row.get("result")
            if not isinstance(result_value, Mapping) or result_value.get("formal_operation_id") != formal:
                continue
            if (
                row.get("caller_pid_starttime") is not None
                and intent.get("pid_starttime") is not None
                and row.get("caller_pid_starttime") != intent.get("pid_starttime")
            ):
                continue
            raw_files = row.get("raw_files")
            if not isinstance(raw_files, Mapping) or set(raw_files) != {"out", "err"}:
                continue
            valid = True
            for item in raw_files.values():
                if not isinstance(item, Mapping):
                    valid = False
                    break
                path = Path(str(item.get("path", "")))
                try:
                    if path.is_symlink() or job_dir.resolve() not in path.resolve().parents:
                        valid = False
                        break
                    raw = path.read_bytes()
                except OSError:
                    valid = False
                    break
                if len(raw) != item.get("length") or sha256(raw) != item.get("sha256"):
                    valid = False
                    break
            if valid:
                return True
        return False

    def _write_declarations(self, job: Mapping[str, Any], authorized: Mapping[str, Any], declarations: Any | None = None, *, name: str = "approval.json") -> Path:
        if declarations is None:
            declarations = authorized.get("declarations")
        if not isinstance(declarations, list):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        # The API CLI is the authority for the non-secret declaration.  It is
        # still schema-checked before the official producer consumes it.
        normalized: list[dict[str, Any]] = []
        for item in declarations:
            if not isinstance(item, dict) or set(item) != {
                "provider", "proxmox_node", "proxmox_vm_id", "connection_id", "certificate_policy"
            }:
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            if (
                item["provider"] != "primary"
                or not isinstance(item["proxmox_node"], str)
                or not _SAFE_NODE_RE.fullmatch(item["proxmox_node"])
                or type(item["proxmox_vm_id"]) is not int
                or not 0 <= item["proxmox_vm_id"] <= 2**31 - 1
                or not isinstance(item["connection_id"], str)
                or not _SAFE_ID_RE.fullmatch(item["connection_id"])
                or item["certificate_policy"] not in CERTIFICATE_POLICIES
            ):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            normalized.append(dict(item))
        path = Path(job["job_dir"]) / name
        payload = {"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": normalized}
        JobStore._atomic_write(path, canonical_bytes(payload))
        return path

    @staticmethod
    def _official_generator():
        source_path = Path(__file__).resolve().parents[2] / "deploy" / "p2-003" / "scripts" / "p2-003e-generate-catalog.py"
        package_path = Path(__file__).resolve().parents[2] / "scripts" / "p2-003e-generate-catalog.py"
        path = next((item for item in (source_path, package_path) if item.is_file() and not item.is_symlink()), None)
        if path is None:
            raise OnboardingEffectUnknown("HOST_SOURCE_MISMATCH")
        spec = importlib.util.spec_from_file_location("_remote_ops_catalog_generator", path)
        if spec is None or spec.loader is None:
            raise OnboardingEffectUnknown("HOST_SOURCE_MISMATCH")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _write_candidate(self, job: Mapping[str, Any], credentials: Mapping[str, Any], authorized: Mapping[str, Any]) -> tuple[Path, str]:
        mode = str(authorized["mode"])
        target = authorized.get("target")
        if not isinstance(target, Mapping):
            target = authorized
        connection_id = target.get("connection_id")
        if not isinstance(connection_id, str) or not _SAFE_ID_RE.fullmatch(connection_id):
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        candidate = Path(job["job_dir"]) / "candidate" / "connection_catalog"
        candidate.parent.mkdir(mode=0o700, exist_ok=True)
        # The worker binds ``catalog_base_path`` before calling this method.
        # Keep the private generator seam usable for existing unit fixtures
        # that exercise candidate encoding without a durable JobStore job.
        base_catalog = (
            self._job_catalog_path(job)
            if job.get("catalog_base_path") is not None
            else self.catalog_path
        )
        if not base_catalog.is_file() or base_catalog.is_symlink():
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        original = base_catalog.read_bytes()
        store = getattr(self, "asset_store", None)
        if store is not None:
            from .asset_store import identity, merged_catalog
            merged_catalog(store, original, sealed=True)
            if identity(connection_id) in store.index():
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        policy = target.get("certificate_policy", "STRICT")
        if policy not in CERTIFICATE_POLICIES:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        generator = self._official_generator()
        if mode == OnboardingMode.CREDENTIAL_UPDATE.value:
            updated = self._update_catalog_credentials(
                original if store is None else store.base_record(original, connection_id, sealed=True),
                connection_id=connection_id,
                credentials=credentials,
                properties_escape=generator.properties_escape,
            )
            if store is not None:
                from .c2_shared import catalog
                from .asset_store import record_bytes
                replacement = store.seal_record(updated, connection_id)
                updated = b"".join(
                    replacement if name == connection_id else record_bytes(original, name)
                    for name in catalog.parse_catalog_inventory(original).records
                )
                merged_catalog(store, updated, sealed=True)
            JobStore._atomic_write(candidate, updated)
            return candidate, connection_id
        hostname = credentials["hostname"]
        port = credentials["port"]
        username = credentials["username"]
        domain = credentials.get("domain")
        record = generator.CatalogRecord(
            connection_id,
            hostname,
            str(port),
            username,
            credentials["password"],
            domain,
            policy in {"TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"},
        )
        # Use the official generator's record encoder, while preserving every
        # unrelated byte in the shadow catalog.  ``write_catalog(upsert)``
        # intentionally normalizes comments/blank lines for its standalone
        # CLI; onboarding must retain the old catalog's bytes and only replace
        # the selected connection rows.
        encoded_rows = [row.encode("iso-8859-1") for row in generator._record_rows(record)]
        if store is not None:
            encoded_rows = store.seal_record(b"\n".join(encoded_rows) + b"\n", connection_id).splitlines()
        prefix = f"connection.{connection_id}.".encode("ascii")
        kept = [line for line in original.splitlines(keepends=True)
                if not line.lstrip().startswith((prefix + b"parameter.", prefix + b"protocol="))]
        newline = b"\r\n" if b"\r\n" in original else b"\n"
        base = b"".join(kept)
        if base and not base.endswith((b"\n", b"\r")):
            base += newline
        updated = base + newline.join(encoded_rows) + newline
        if store is not None:
            merged_catalog(store, updated, sealed=True)
        JobStore._atomic_write(candidate, updated)
        return candidate, connection_id

    @staticmethod
    def _update_catalog_credentials(
        raw: bytes,
        *,
        connection_id: str,
        credentials: Mapping[str, Any],
        properties_escape: Callable[[str], str],
    ) -> bytes:
        """Change only credential properties, retaining every other byte."""

        prefix = f"connection.{connection_id}.parameter."
        updates: dict[str, str] = {
            key: str(credentials[key]) for key in ("hostname", "port", "password")
            if key in credentials and credentials[key] not in (None, "")
        }
        if credentials.get("username_action") == "SET":
            updates["username"] = str(credentials["username"])
        remove = {"domain"} if credentials.get("domain_action") == "CLEAR" else set()
        if credentials.get("domain_action") == "SET":
            updates["domain"] = str(credentials["domain"])
        seen: set[str] = set()
        lines: list[bytes] = []
        for line in raw.splitlines(keepends=True):
            body = line.rstrip(b"\r\n")
            ending = line[len(body) :]
            try:
                text = body.decode("iso-8859-1")
            except UnicodeDecodeError:
                raise OnboardingEffectUnknown("SOURCE_CHANGED") from None
            stripped = text.lstrip(" \t\f")
            if not stripped or stripped.startswith(("#", "!")):
                lines.append(line)
                continue
            delimiter = next((index for index, char in enumerate(stripped) if char in "=:") , None)
            if delimiter is None:
                lines.append(line)
                continue
            key = stripped[:delimiter].rstrip(" \t\f")
            if not key.startswith(prefix):
                lines.append(line)
                continue
            property_name = key[len(prefix) :]
            if property_name not in updates and property_name not in remove:
                lines.append(line)
                continue
            if property_name in seen:
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            seen.add(property_name)
            if property_name in remove:
                continue
            leading = text[: len(text) - len(stripped)]
            key_and_delimiter = leading + stripped[: delimiter + 1]
            replacement = key_and_delimiter + properties_escape(updates[property_name])
            lines.append(replacement.encode("iso-8859-1") + ending)
        required = set(updates) - {"domain"}
        if not required <= seen:
            raise OnboardingEffectUnknown("TARGET_CHANGED")
        if "domain" in updates and "domain" not in seen:
            newline = b"\r\n" if b"\r\n" in raw else b"\n"
            if lines and not lines[-1].endswith((b"\n", b"\r")):
                lines.append(newline)
            lines.append(
                (f"connection.{connection_id}.parameter.domain=" + properties_escape(updates["domain"])).encode("iso-8859-1")
                + newline
            )
        return b"".join(lines)

    def _produce_state(self, *, job: Mapping[str, Any], candidate: Path, approval: Path, output: Path, authorized: Mapping[str, Any], state: str) -> Mapping[str, Any]:
        producer = self.producer
        if producer is None:
            from .c2_producer import DockerSourceReader, produce

            if self.reader is None or not self.provider_values:
                raise OnboardingEffectUnknown("CONFIG_FAILED")
            reader = self.reader
            if isinstance(reader, Mapping):
                reader = DockerSourceReader(Path(reader["root"]), str(reader["project"]))
            policy_values = (
                self._current_revision_values()
                if self.config_workflow is not None
                else self.provider_values
            )
            policy_enabled = _strict_bool(
                policy_values.get(COMPANY_CERTIFICATE_POLICY_KEY), default=False
            )
            return produce(
                reader=reader,
                catalog_path=candidate,
                declarations_path=approval,
                output=output,
                environment=self.environment,
                version_root=self.runtime_root,
                source_commit=self.source_commit,
                state=state,
                provider_values=self.provider_values,
                pve_host_mapping=self.pve_host_mapping,
                company_test_policy_enabled=policy_enabled,
            )
        return dict(
            producer(
                reader=self.reader,
                catalog_path=candidate,
                declarations_path=approval,
                output=output,
                environment=self.environment,
                version_root=self.runtime_root,
                source_commit=self.source_commit,
                state=state,
                provider_values=self.provider_values,
                pve_host_mapping=self.pve_host_mapping,
                authorized=authorized,
            )
        )

    def _guard_company_config_effect(
        self, job: Mapping[str, Any], phase: str, plan_payload: Mapping[str, Any],
    ) -> None:
        """Authorize a new child against its actual base and owned source.

        Called only by first apply, under the normal engine's high lock.
        Historical proof readers and confirm/end never enter this gate.
        """

        company = "COMPANY_TEST_VM_EXCEPTION"
        declarations = [
            item for name in ("old_declarations", "new_declarations", "shadow_declarations", "active_declarations")
            for item in job.get(name, ()) if isinstance(item, Mapping)
        ]
        company_required = job.get("certificate_policy") == company or any(
            item.get("certificate_policy") == company for item in declarations
        )
        if not company_required and not job.get("connection_edit_instance_id"):
            return
        frozen = _freeze_policy_fields(job)
        if job.get("connection_edit_instance_id"):
            original = _C2_SOURCE.declarations(job["old_declarations"])
            selected = [item for item in original if item["connection_id"] == job["connection_id"]]
            if (
                len(selected) != 1 or not frozen
                or selected[0]["certificate_policy"] != frozen["certificate_policy"]
                or _C2_SOURCE.declarations(job["new_declarations"]) not in (selected, original)
                or _C2_SOURCE.declarations(job["shadow_declarations"]) != original
                or _C2_SOURCE.declarations(job["active_declarations"]) != original
            ):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        elif any(item.get("certificate_policy") == company for item in job.get("new_declarations", ())):
            if not frozen or frozen["certificate_policy"] != company:
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        trusted = self._trusted_policy_snapshot()
        if company_required and trusted["company_test_rdp_certificate_exception_enabled"] is not True:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        application = self.config_workflow.application
        current = application.store.current()
        plan = plan_payload.get("operation_plan")
        config_plan = plan_payload.get("config_plan")
        operation_id = str(job["operation_id"])
        if (
            current is None or not isinstance(plan, Mapping) or not isinstance(config_plan, Mapping)
            or plan.get("kind") != "config" or plan.get("environment") != self.environment
            or plan.get("base_revision") != current.revision
            or config_plan.get("base_revision") != current.revision
            or plan.get("target_revision") != f"onboarding-{operation_id}-{phase}"
            or config_plan.get("target_revision") != plan.get("target_revision")
            or plan.get("source_commit") != self.source_commit
            or plan.get("version_root") != str(self.runtime_root)
            or plan.get("metadata", {}).get("config_plan") != config_plan
        ):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        # Revalidate the immutable config fingerprint/current/env/CAS input
        # used by normal apply. This does not take another high lock.
        application._config_plan_from_mapping(config_plan)
        base = application.store.read_revision(current.revision)
        source = _C2_SOURCE.parse_source(base.values.get("APP_REGISTRATION_SOURCE_JSON"))
        if phase == "staged-off":
            if (
                current.revision != job.get("catalog_base_revision")
                or source.state != "ACTIVE"
                or source.marker != job.get("source_version_marker")
                or canonical_bytes(list(source.declared)) != canonical_bytes(job.get("old_declarations", []))
            ):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
        else:
            previous = {"shadow-reload": "staged-off", "active": "shadow-reload"}.get(phase)
            output_field = {"shadow-reload": "staged_off_output_path", "active": "shadow_output_path"}.get(phase)
            output = self._job_file(job, job.get(output_field))
            if previous is None or output is None or current.revision != f"onboarding-{operation_id}-{previous}":
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            previous_source = _C2_SOURCE.parse_source(json.loads(output.read_text())["APP_REGISTRATION_SOURCE_JSON"])
            binding = job.get("config_phase_bindings", {}).get(previous, {})
            formal = binding.get("operation_id")
            if not isinstance(formal, str):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            journal = application.engine._read_journal(application.engine._journal_path(formal))
            previous_plan = journal.get("plan")
            if (
                source.mapping() != previous_source.mapping()
                or journal.get("operation_id") != formal or journal.get("kind") != "config"
                or journal.get("status") not in {"COMMITTED", "COMPLETE"}
                or journal.get("external_effects_confirmed") is not True
                or journal.get("effect_completed") is not True
                or not isinstance(previous_plan, Mapping)
                or previous_plan.get("target_revision") != current.revision
                or sha256(canonical_bytes(dict(previous_plan))) != binding.get("plan_sha256")
            ):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")

    def _guard_connection_effect(
        self, job: Mapping[str, Any], phase: str, store: JobStore
    ) -> None:
        if job.get("mode") != OnboardingMode.CREDENTIAL_UPDATE.value:
            return
        credentials = store.load_credentials(job["operation_id"])
        if "revision" not in credentials:
            if job.get("connection_edit_instance_id"):
                raise OnboardingEffectUnknown("SOURCE_CHANGED")
            return
        instance_id = job.get("connection_edit_instance_id")
        target = self._resume_authorized(job)["target"]
        base = (self._job_catalog_path(job), job["catalog_base_sha256"], job["catalog_base_revision"])
        if not hmac.compare_digest(
            credentials["revision"],
            self._connection_revision(
                store, instance_id, target, target["certificate_policy"], base,
                job["source_version_marker"],
            ),
        ):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        self._connection_binding(target)
        candidate = self._resume_candidate(job)
        owner = 0 if store.require_root else None
        raw = read_ordinary(base[0], expected_uid=owner, private=True)
        if sha256(raw) != base[1]:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        expected = self._update_catalog_credentials(
            raw, connection_id=target["connection_id"], credentials=credentials,
            properties_escape=self._official_generator().properties_escape,
        )
        if not hmac.compare_digest(read_ordinary(candidate, expected_uid=owner, private=True), expected):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        path, digest, revision = self._current_catalog_path()
        if phase == "staged-off" and (path, digest, revision) != base:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        expected_path, expected_digest = (candidate, sha256(expected)) if phase == "active" else base[:2]
        if (path, digest) != (expected_path, expected_digest) or not self._verify_loaded_catalog(path):
            raise OnboardingEffectUnknown("SOURCE_CHANGED")

    def _authorize_config_effect(
        self,
        context: ExecutionContext,
        operation_id: str,
        phase: str,
        plan_payload: Mapping[str, Any],
    ) -> None:
        try:
            job = context.store.load_job(operation_id)
            self._guard_company_config_effect(job, phase, plan_payload)
            self._guard_connection_effect(job, phase, context.store)
        except (OSError, KeyError, TypeError, ValueError, ReleaseError):
            # A durable plan/child binding is not an issued operation. A
            # later confirm must re-enter first-issue authorization for this
            # same phase, never adopt the preceding child's receipt.
            context.store.update_job(operation_id, confirm_resume_stage=OnboardingStage.STAGING.value)
            raise OnboardingEffectUnknown("SOURCE_CHANGED") from None

    @staticmethod
    def _bind_formal_operation(
        context: ExecutionContext,
        operation_id: str,
        phase: str,
        child_id: str,
        plan_payload: Mapping[str, Any],
    ) -> None:
        plan = plan_payload.get("operation_plan")
        if not isinstance(plan, Mapping) or plan.get("operation_id") != child_id or plan.get("kind") != "config":
            raise OnboardingEffectUnknown("CONFIG_EFFECT_UNKNOWN")
        job = context.store.load_job(operation_id)
        bindings = dict(job.get("config_phase_bindings", {}))
        # Preserve a legacy predecessor's real child binding when the new
        # phase is first planned. The formal journal remains the authority.
        if job.get("formal_phase") in {"staged-off", "shadow-reload", "active"}:
            previous = job["formal_phase"]
            previous_id = job.get("active_formal_operation_id" if previous == "active" else "formal_operation_id")
            if isinstance(previous_id, str) and isinstance(job.get("formal_plan_sha256"), str):
                bindings.setdefault(previous, {"operation_id": previous_id, "plan_sha256": job["formal_plan_sha256"]})
        binding = {"operation_id": child_id, "plan_sha256": sha256(canonical_bytes(dict(plan)))}
        if phase in bindings and bindings[phase] != binding:
            raise OnboardingEffectUnknown("SOURCE_CHANGED")
        bindings[phase] = binding
        changes = {
            "formal_phase": phase,
            "formal_plan_sha256": sha256(canonical_bytes(dict(plan))),
            "config_phase_bindings": bindings,
        }
        changes["active_formal_operation_id" if phase == "active" else "formal_operation_id"] = child_id
        context.store.update_job(operation_id, **changes)

    def _fail_unstarted_edit(self, context: ExecutionContext, reason: str) -> AdapterResult:
        operation_id = context.operation_id
        job = context.store.update_job(operation_id, pending_edit_failure=reason)
        response = self._cli(
            "report", operation_id,
            {
                "sequence": job["sequence"] + 1,
                "status": "FAILED", "stage": "FAILED", "reason_code": reason,
                "credentials_received": True,
            },
            context, "FAILED",
        )
        self._check_reply(response, operation_id)
        operation = self._operation(response)
        if operation.get("status") != "FAILED" or operation.get("stage") != "FAILED":
            raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
        return AdapterResult("FAILED", "FAILED", reason, clear_credentials=True)

    def _edit_receipt(self, response, context, revision, *, expected=None):
        self._check_reply(response, context.operation_id)
        proof = response.get("asset_update")
        operation = self._operation(response)
        if (
            not isinstance(proof, Mapping)
            or proof.get("connection_revision") != revision
            or operation.get("mode") != "CREDENTIAL_UPDATE"
            or (expected is not None and dict(proof) != expected)
        ):
            raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
        outcome = proof.get("outcome")
        if outcome == "APPLIED" and operation.get("status") == "COMPLETED":
            instance = _canonical_uuid(operation.get("instance_id"))
            if operation.get("result_instance_id") != instance or not re.fullmatch(
                "[0-9a-f]{64}", str(proof.get("applied_revision"))
            ):
                raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
            return AdapterResult("PASS", "COMPLETED", fields={"result_instance_id": instance},
                                 clear_credentials=True)
        if outcome == "NOT_APPLIED" and operation.get("status") == "FAILED":
            return AdapterResult("FAILED", "FAILED", "CONFIG_FAILED", clear_credentials=True)
        if (outcome != "PENDING" or operation.get("status") not in {"APPLYING", "NEEDS_ATTENTION"}
                or expected is not None):
            raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
        return None

    def _finish_edit(self, context, revision, applied=None):
        payload = {"connection_revision": revision, "outcome": "NOT_APPLIED"}
        if applied is not None:
            payload.update(outcome="APPLIED", applied_revision=applied)
        result = self._cli("finish-asset-update", context.operation_id, payload, context, "REGISTERED")
        return self._edit_receipt(result, context, revision, expected={"applied_revision": None, **payload})

    def _edit_asset(self, job, credentials, context):
        from .asset_store import identity

        operation_id = context.operation_id
        revision = credentials["revision"]
        store = self.asset_store
        with store.writer():
            if job.get("host_phase") == "asset-update":
                observed = self._cli("inspect", operation_id, {}, context, "VERIFYING_JAVA")
                self._check_reply(observed, operation_id)
                if observed.get("asset_update") is not None:
                    terminal = self._edit_receipt(observed, context, revision)
                    if terminal is not None:
                        return terminal
                target = dict(self._operation(observed))
                target.setdefault("connection_id", job["connection_id"])
                if observed.get("asset_update") is None and job.get("asset_publish_intent"):
                    raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
            else:
                if job.get("pending_edit_failure") in _EDIT_REJECTION_CODES:
                    return self._fail_unstarted_edit(context, job["pending_edit_failure"])
                try:
                    target = self._authorized(operation_id, context)
                    self.connection_projection(target, context.store, expected=revision)
                except OnboardingEffectUnknown as failure:
                    if failure.code in _EDIT_REJECTION_CODES:
                        return self._fail_unstarted_edit(context, failure.code)
                    raise
                job = context.store.update_job(
                    operation_id, host_phase="asset-update", connection_id=target["connection_id"],
                    connection_edit_instance_id=target["instance_id"],
                )
            connection = target["connection_id"]
            if (
                connection != job["connection_id"]
                or target["instance_id"] != job["connection_edit_instance_id"]
                or target["mode"] != "CREDENTIAL_UPDATE"
            ):
                raise OnboardingEffectUnknown("TARGET_CHANGED")
            begin = self._cli("begin-asset-update", operation_id, {"connection_revision": revision},
                              context, "PREPARING")
            terminal = self._edit_receipt(begin, context, revision)
            if terminal:
                return terminal
            context.transition(status="APPLYING", stage="APPLYING_CATALOG")
            current = store.index().get(identity(connection))
            if current != operation_id:
                if job.get("asset_publish_intent"):
                    if current != job.get("previous_asset_version"):
                        raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
                    return self._finish_edit(context, revision)
                try:
                    base = self._current_catalog_path()
                    self.connection_projection(target, context.store, expected=revision, base=base)
                    raw = read_ordinary(base[0], expected_uid=0 if context.store.require_root else None,
                                        private=True)
                    if sha256(raw) != base[1]:
                        raise OnboardingEffectUnknown("SOURCE_CHANGED")
                    record, previous = store.effective(raw, connection)
                    if previous != current:
                        raise OnboardingEffectUnknown("SOURCE_CHANGED")
                    candidate = self._update_catalog_credentials(
                        record, connection_id=connection, credentials=credentials,
                        properties_escape=self._official_generator().properties_escape,
                    )
                    _connection_values(candidate, connection, job["certificate_policy"])
                    store.stage(connection, operation_id, candidate)
                    self.reader.verify_asset(store, connection, operation_id, base[1], candidate=True)
                    self.connection_projection(target, context.store, expected=revision, base=base)
                except (ReleaseError, OSError, ValueError):
                    return self._finish_edit(context, revision)
                context.store.update_job(operation_id, asset_publish_intent=True,
                                         previous_asset_version=previous, asset_base_digest=base[1])
                context.intent(stage="ACTIVATING", argv=["asset-store", "publish", operation_id],
                               effect="publish-asset-version")
                store.publish(connection, previous, operation_id)
                context.result(stage="ACTIVATING", result={"status": "PUBLISHED"})
            fresh = context.store.load_job(operation_id)
            base = self._current_catalog_path()
            if not fresh.get("asset_publish_intent") or fresh.get("asset_base_digest") != base[1]:
                raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
            context.transition(status="APPLYING", stage="VERIFYING_JAVA")
            self.reader.verify_asset(store, connection, operation_id, base[1], candidate=False)
            applied = self.connection_projection(target, context.store, base=base)["revision"]
            if store.index().get(identity(connection)) != operation_id:
                raise OnboardingEffectUnknown("CONFIRMATION_REQUIRED")
            return self._finish_edit(context, revision, applied)

    def execute(self, job: Mapping[str, Any], credentials: Mapping[str, Any], context: ExecutionContext) -> AdapterResult:
        if job.get("asset_edit") is True:
            return self._edit_asset(job, credentials, context)
        operation_id = str(job["operation_id"])
        resumed = self._resume_tail(job, context)
        if resumed is not None:
            return resumed
        unstarted_edit = (
            "revision" in credentials and job.get("status") in {"QUEUED", "WAITING_FOR_IDLE"}
            and not job.get("host_phase") and not job.get("candidate_catalog")
        )
        if unstarted_edit and job.get("pending_edit_failure") in _EDIT_REJECTION_CODES:
            return self._fail_unstarted_edit(context, job["pending_edit_failure"])
        try:
            authorized = self._authorized(operation_id, context)
            if "revision" in credentials:
                self.connection_projection(authorized, context.store, expected=credentials["revision"])
            if not isinstance(self._declarations(authorized, "old_declarations", "oldD"), list) or not isinstance(self._declarations(authorized, "new_declarations", "declarations"), list):
                return AdapterResult("NEEDS_ATTENTION", OnboardingStage.PREPARING.value, "SOURCE_CHANGED")
            begin = self._cli("begin-maintenance", operation_id, {}, context, OnboardingStage.WAITING_FOR_IDLE.value)
        except OnboardingEffectUnknown as failure:
            if unstarted_edit and failure.code in _EDIT_REJECTION_CODES:
                return self._fail_unstarted_edit(context, failure.code)
            raise
        generation = self._response_generation(begin)
        if generation is None:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.WAITING_FOR_IDLE.value, "CONFIRMATION_REQUIRED")
        context.store.update_job(operation_id, generation=generation)
        self._check_reply(begin, operation_id, generation)
        if self._response_status(begin) in {OnboardingStatus.WAITING_FOR_IDLE.value, "WAITING_FOR_IDLE"}:
            self._report(operation_id, generation, status=OnboardingStatus.WAITING_FOR_IDLE.value, stage=OnboardingStage.WAITING_FOR_IDLE.value, reason_code="WAITING_FOR_IDLE", context=context)
            return AdapterResult("WAITING", OnboardingStage.WAITING_FOR_IDLE.value, "WAITING_FOR_IDLE", retry_after_seconds=2.0)
        if self._response_status(begin) not in {OnboardingStatus.APPLYING.value, "MAINTENANCE", "ACCEPTED", "PASS"}:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.WAITING_FOR_IDLE.value, "WORKSPACE_CONFIGURATION_MAINTENANCE")
        if self.config_workflow is None:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.APPLYING_CATALOG.value, "CONFIG_FAILED")
        base_catalog, base_catalog_digest = self._bind_job_catalog(job, authorized, context)
        job = context.store.load_job(operation_id)
        if "revision" in credentials:
            self.connection_projection(
                authorized, context.store, expected=credentials["revision"],
                base=(base_catalog, base_catalog_digest, job["catalog_base_revision"]),
            )
            job = context.store.update_job(
                operation_id, connection_edit_instance_id=authorized["instance_id"]
            )
        target = authorized.get("target") if isinstance(authorized.get("target"), Mapping) else authorized
        old_declarations = self._declarations(authorized, "old_declarations", "oldD")
        new_declarations = self._declarations(authorized, "new_declarations", "declarations")
        shadow_declarations = self._declarations(authorized, "shadow_declarations")
        if shadow_declarations is None and isinstance(old_declarations, list) and isinstance(new_declarations, list):
            by_id = {item.get("connection_id"): item for item in [*old_declarations, *new_declarations] if isinstance(item, Mapping)}
            shadow_declarations = list(by_id.values())
        active_declarations = self._declarations(authorized, "active_declarations", "new_declarations", "declarations")
        context.intent(
            stage=OnboardingStage.PREPARING.value,
            argv=["catalog", "candidate-write", "<server-owned-job>"],
            effect="catalog-candidate-write",
        )
        candidate, connection_id = self._write_candidate(job, credentials, authorized)
        context.store.update_job(
            operation_id,
            candidate_catalog=str(candidate),
            catalog_base_sha256=base_catalog_digest,
            connection_id=connection_id,
            source_version_marker=authorized.get("source_version_marker", target.get("source_version_marker")),
            vm_name=authorized.get("vm_name", target.get("vm_name")),
        )
        # 1. Move the API source to STAGED with the old catalog and old D.
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.STAGING.value, reason_code="NONE", generation=generation, host_phase="staged-off")
        self._report(operation_id, generation, status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.STAGING.value, reason_code="NONE", context=context)
        context.intent(
            stage=OnboardingStage.STAGING.value,
            argv=["registration-source", "approval", "STAGED", "old"],
            effect="approval-old-write",
        )
        old_approval = self._write_declarations(job, authorized, old_declarations, name="approval-old.json")
        old_output = Path(job["job_dir"]) / "producer-staged-off"
        context.intent(
            stage=OnboardingStage.STAGING.value,
            argv=["registration-source", "produce", "STAGED", "old"],
            effect="official-c2-producer",
        )
        staged_off = self._produce_state(job=job, candidate=base_catalog, approval=old_approval, output=old_output, authorized=authorized, state="STAGED")
        context.result(stage=OnboardingStage.STAGING.value, result=staged_off)
        staged_off_path = staged_off.get("output_path")
        if not isinstance(staged_off_path, str) or not Path(staged_off_path).is_file():
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.STAGING.value, "CONFIG_FAILED")
        context.store.update_job(operation_id, staged_off_output_path=staged_off_path, staged_off_approval_path=str(old_approval))
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.APPLYING_CATALOG.value, reason_code="NONE", generation=generation, host_phase="staged-off")
        context.intent(
            stage=OnboardingStage.APPLYING_CATALOG.value,
            argv=["config", "import-plan-apply", "staged-off"],
            effect="normal-config-import-plan-apply",
        )
        staged_applied = self.config_workflow.apply(operation_id=operation_id, generation=generation, source_values=Path(staged_off_path), candidate_catalog=base_catalog, mode=authorized["mode"], phase="staged-off", catalog_path=base_catalog, before_apply=lambda child, plan: self._bind_formal_operation(context, operation_id, "staged-off", child, plan), before_effect=lambda plan: self._authorize_config_effect(context, operation_id, "staged-off", plan))
        context.result(stage=OnboardingStage.APPLYING_CATALOG.value, result=staged_applied if isinstance(staged_applied, Mapping) else {})
        self._remember_config_issue(context, operation_id, "staged-off", staged_applied)
        if not isinstance(staged_applied, Mapping) or staged_applied.get("status") not in {"COMMITTED", "PASS", "SUCCESS"}:
            code = str(staged_applied.get("reason_code", "CONFIG_EFFECT_UNKNOWN")) if isinstance(staged_applied, Mapping) else "CONFIG_EFFECT_UNKNOWN"
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.APPLYING_CATALOG.value, code if code in REASON_CODES else "CONFIG_EFFECT_UNKNOWN")
        if isinstance(staged_applied.get("formal_operation_id"), str):
            context.store.update_job(operation_id, formal_operation_id=staged_applied["formal_operation_id"])
        # 2. Publish the shadow catalog path via normal config planning; the
        # existing publisher changes only .env/Compose and recreates Guac.
        if sha256(base_catalog.read_bytes()) != context.store.load_job(operation_id).get("catalog_base_sha256"):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.STAGING.value, "SOURCE_CHANGED")
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.STAGING.value, reason_code="NONE", generation=generation, host_phase="shadow-reload")
        context.intent(
            stage=OnboardingStage.STAGING.value,
            argv=["registration-source", "approval", "STAGED", "shadow"],
            effect="approval-shadow-write",
        )
        shadow_approval = self._write_declarations(job, authorized, shadow_declarations, name="approval-shadow.json")
        shadow_output = Path(job["job_dir"]) / "producer-shadow"
        context.intent(
            stage=OnboardingStage.STAGING.value,
            argv=["registration-source", "produce", "STAGED", "shadow"],
            effect="official-c2-producer",
        )
        shadow = self._produce_state(job=job, candidate=candidate, approval=shadow_approval, output=shadow_output, authorized=authorized, state="STAGED")
        context.result(stage=OnboardingStage.STAGING.value, result=shadow)
        shadow_path = shadow.get("output_path")
        if not isinstance(shadow_path, str) or not Path(shadow_path).is_file():
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.STAGING.value, "CONFIG_FAILED")
        context.store.update_job(operation_id, shadow_output_path=shadow_path, shadow_approval_path=str(shadow_approval))
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.APPLYING_CATALOG.value, reason_code="NONE", generation=generation, host_phase="shadow-reload")
        context.intent(
            stage=OnboardingStage.APPLYING_CATALOG.value,
            argv=["config", "import-plan-apply", "shadow-reload"],
            effect="normal-config-import-plan-apply",
        )
        shadow_applied = self.config_workflow.apply(operation_id=operation_id, generation=generation, source_values=Path(shadow_path), candidate_catalog=candidate, mode=authorized["mode"], phase="shadow-reload", catalog_path=candidate, before_apply=lambda child, plan: self._bind_formal_operation(context, operation_id, "shadow-reload", child, plan), before_effect=lambda plan: self._authorize_config_effect(context, operation_id, "shadow-reload", plan))
        context.result(stage=OnboardingStage.APPLYING_CATALOG.value, result=shadow_applied if isinstance(shadow_applied, Mapping) else {})
        self._remember_config_issue(context, operation_id, "shadow-reload", shadow_applied)
        if not isinstance(shadow_applied, Mapping) or shadow_applied.get("status") not in {"COMMITTED", "PASS", "SUCCESS"}:
            code = str(shadow_applied.get("reason_code", "CONFIG_EFFECT_UNKNOWN")) if isinstance(shadow_applied, Mapping) else "CONFIG_EFFECT_UNKNOWN"
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.APPLYING_CATALOG.value, code if code in REASON_CODES else "CONFIG_EFFECT_UNKNOWN")
        if isinstance(shadow_applied.get("formal_operation_id"), str):
            context.store.update_job(operation_id, formal_operation_id=shadow_applied["formal_operation_id"])
        # The shadow catalog is still an APPLYING effect.  Registration only
        # becomes visible after ACTIVE has been produced and applied; moving
        # to REGISTERING here would make the next ACTIVATING projection a
        # forbidden status regression in the API sequence guard.
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", generation=generation, host_phase="shadow-reload")
        self._report(operation_id, generation, status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", context=context)
        inspect = self._cli("inspect", operation_id, {}, context, OnboardingStage.VERIFYING_JAVA.value)
        self._check_reply(inspect, operation_id, generation)
        if self._response_status(inspect) not in {"APPLYING", "REGISTERING", "COMPLETED"} or not self._verify_java_active(context.store.load_job(operation_id)):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.VERIFYING_JAVA.value, "JAVA_LOAD_UNCONFIRMED")
        # 3. Prove the Java-loaded shadow, then activate source/API only.
        context.transition(status=OnboardingStatus.APPLYING.value, stage=OnboardingStage.ACTIVATING.value, reason_code="NONE", generation=generation, host_phase="active")
        context.intent(
            stage=OnboardingStage.ACTIVATING.value,
            argv=["registration-source", "approval", "ACTIVE", "active"],
            effect="approval-active-write",
        )
        active_approval = self._write_declarations(job, authorized, active_declarations, name="approval-active.json")
        active_output = Path(job["job_dir"]) / "producer-active"
        context.intent(
            stage=OnboardingStage.ACTIVATING.value,
            argv=["registration-source", "produce", "ACTIVE", "active"],
            effect="official-c2-producer",
        )
        active = self._produce_state(job=job, candidate=candidate, approval=active_approval, output=active_output, authorized=authorized, state="ACTIVE")
        context.result(stage=OnboardingStage.ACTIVATING.value, result=active)
        active_path = active.get("output_path")
        activate = getattr(self.config_workflow, "activate", None)
        if not callable(activate) or not isinstance(active_path, str) or not Path(active_path).is_file():
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.ACTIVATING.value, "CONFIG_FAILED")
        context.store.update_job(operation_id, active_output_path=active_path, active_approval_path=str(active_approval))
        context.intent(
            stage=OnboardingStage.ACTIVATING.value,
            argv=["config", "import-plan-apply", "active"],
            effect="normal-config-import-plan-apply",
        )
        active_applied = activate(operation_id=operation_id, generation=generation, source_values=Path(active_path), candidate_catalog=candidate, mode=authorized["mode"], before_apply=lambda child, plan: self._bind_formal_operation(context, operation_id, "active", child, plan), before_effect=lambda plan: self._authorize_config_effect(context, operation_id, "active", plan))
        context.result(stage=OnboardingStage.ACTIVATING.value, result=active_applied if isinstance(active_applied, Mapping) else {})
        self._remember_config_issue(context, operation_id, "active", active_applied)
        if not isinstance(active_applied, Mapping) or active_applied.get("status") not in {"COMMITTED", "PASS", "SUCCESS"}:
            code = str(active_applied.get("reason_code", "CONFIG_EFFECT_UNKNOWN")) if isinstance(active_applied, Mapping) else "CONFIG_EFFECT_UNKNOWN"
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.ACTIVATING.value, code if code in REASON_CODES else "CONFIG_EFFECT_UNKNOWN")
        active_changes: dict[str, Any] = {
            "current_source_version_marker": self._source_marker(Path(active_path))
            or context.store.load_job(operation_id).get(
                "current_source_version_marker", context.store.load_job(operation_id).get("source_version_marker")
            )
        }
        if isinstance(active_applied.get("formal_operation_id"), str):
            active_changes["active_formal_operation_id"] = active_applied["formal_operation_id"]
        context.store.update_job(operation_id, **active_changes)
        context.transition(status=OnboardingStatus.REGISTERING.value, stage=OnboardingStage.VERIFYING_JAVA.value, reason_code="NONE", generation=generation, host_phase="active")
        return self._finish_registration(context.store.load_job(operation_id), generation, context)

    def confirm(self, job: Mapping[str, Any], credentials: Mapping[str, Any], context: ExecutionContext) -> AdapterResult:
        if job.get("asset_edit") is True:
            return self._edit_asset(job, credentials, context)
        # Confirm never replays up/stop/disable.  The config workflow must
        # inspect the original immutable operation and only apply a lawful
        # tail/CAS when it can prove the exact target and generation.
        if self.config_workflow is None:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        generation = job.get("generation")
        if job.get("host_phase") == "active" and type(generation) is int and generation > 0:
            registered = self._recover_db_registration(job, generation, context)
            if registered is not None:
                return registered
        resume_job = dict(job)
        if isinstance(job.get("confirm_resume_stage"), str):
            resume_job["stage"] = job["confirm_resume_stage"]
        resumed = self._resume_tail(resume_job, context)
        if resumed is not None:
            return resumed
        if job.get("stage") == OnboardingStage.ACTIVATING.value and not job.get("active_formal_operation_id"):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        generation = job.get("generation")
        if type(generation) is not int or generation < 0:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        inspect = self._cli(
            "inspect",
            str(job["operation_id"]),
            self._root_inspect_payload(job, generation),
            context,
            OnboardingStage.NEEDS_ATTENTION.value,
        )
        self._check_reply(inspect, str(job["operation_id"]), generation)
        if any(self._response_value(inspect, key) is not True for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        context.intent(stage=OnboardingStage.NEEDS_ATTENTION.value, argv=["config", "confirm", "<original-operation>"], effect="confirm-only")
        formal_operation_id = str(job.get("active_formal_operation_id") or job.get("formal_operation_id") or job["operation_id"])
        result = self.config_workflow.confirm(
            operation_id=formal_operation_id,
            generation=generation,
            effect_proof=inspect,
        )
        context.result(stage=OnboardingStage.NEEDS_ATTENTION.value, result=result if isinstance(result, Mapping) else {})
        if not isinstance(result, Mapping) or result.get("status") not in {"PASS", "COMMITTED", "REGISTERED"}:
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")
        return AdapterResult("WAITING", OnboardingStage.REGISTERING.value, "NONE", retry_after_seconds=0.0)


class OnboardingHostService:
    """Private Unix socket endpoint plus one durable worker."""

    def __init__(
        self,
        *,
        socket_path: Path,
        job_root: Path,
        adapter: OnboardingAdapter,
        peer_verifier: PeerIdentityVerifier,
        hmac_key_path: Path | None = None,
        require_root: bool = True,
        poll_interval: float = 2.0,
        max_connections: int = 16,
        socket_gid: int | None = None,
    ):
        self.socket_path = Path(socket_path)
        self.job_root = Path(job_root)
        self.store = JobStore(self.job_root, hmac_key_path=hmac_key_path, require_root=require_root)
        self.store.asset_store = getattr(adapter, "asset_store", None)
        self.adapter = adapter
        self.peer_verifier = peer_verifier
        self.poll_interval = max(0.05, min(float(poll_interval), 60.0))
        self.max_connections = max(1, min(int(max_connections), 64))
        if socket_gid is not None and (type(socket_gid) is not int or socket_gid <= 0):
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        self.socket_gid = socket_gid
        self._listener: socket.socket | None = None
        self._stop = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._server_thread: threading.Thread | None = None
        self._socket_identity: tuple[int, int] | None = None
        self._socket_guard: socket.socket | None = None
        self._queue: list[tuple[float, str]] = []
        self._queued: set[str] = set()
        self._condition = threading.Condition()
        self._connections = threading.BoundedSemaphore(self.max_connections)

    def _prepare_socket(self) -> None:
        if os.name != "posix":
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        parent = self.socket_path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        item = parent.lstat()
        if item.st_uid != 0:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        if self.socket_gid is not None:
            if stat.S_IMODE(item.st_mode) != 0o710 or item.st_gid != self.socket_gid:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        elif stat.S_IMODE(item.st_mode) not in {0o700, 0o710}:
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
        if self.socket_path.exists() or self.socket_path.is_symlink():
            if self.socket_path.is_symlink() or not stat.S_ISSOCK(self.socket_path.lstat().st_mode):
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.settimeout(0.1)
                probe.connect(str(self.socket_path))
            except OSError:
                self.socket_path.unlink()
            else:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            finally:
                probe.close()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.socket_path))
        if self.socket_gid is not None:
            try:
                os.chown(self.socket_path, 0, self.socket_gid)
            except OSError:
                listener.close()
                self.socket_path.unlink(missing_ok=True)
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
        os.chmod(self.socket_path, 0o660)
        try:
            info = self.socket_path.lstat()
            self._socket_identity = (info.st_dev, info.st_ino)
        except OSError:
            listener.close()
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
        try:
            listener.listen(self.max_connections)
            listener.setblocking(False)
            # Keep an independent descriptor reference until every worker has
            # stopped.  A slow worker may leave the path unlinked and rebound;
            # retaining the original socket prevents inode reuse from making
            # the replacement look like our socket during stop cleanup.
            guard = listener.dup()
            identity = os.fstat(guard.fileno())
        except OSError:
            listener.close()
            self.socket_path.unlink(missing_ok=True)
            raise OnboardingSecurityError("HOST_SOURCE_MISMATCH") from None
        self._socket_guard = guard
        self._socket_identity = (identity.st_dev, identity.st_ino)
        self._listener = listener

    def start(self) -> None:
        if self._listener is not None:
            return
        self.store.acquire_worker_lock()
        try:
            self._prepare_socket()
        except Exception:
            self.store.release_worker_lock()
            raise
        self._stop.clear()
        self._worker_thread = threading.Thread(target=self._worker_loop, name="remoteops-onboarding-worker", daemon=True)
        self._server_thread = threading.Thread(target=self._server_loop, name="remoteops-onboarding-socket", daemon=True)
        self._worker_thread.start()
        self._server_thread.start()
        for job in self.store.existing_jobs():
            if job.get("status") in {"QUEUED", "WAITING_FOR_IDLE", "APPLYING", "REGISTERING"}:
                self._schedule(str(job["operation_id"]))

    def serve_forever(self) -> None:
        self.start()
        while not self._stop.wait(0.25):
            pass

    def stop(self) -> None:
        self._stop.set()
        with self._condition:
            self._condition.notify_all()
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        for thread in (self._server_thread, self._worker_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2.0)
        alive = [
            thread
            for thread in (self._server_thread, self._worker_thread)
            if thread is not None and thread.is_alive()
        ]
        if alive:
            # Keep the process lease and socket identity until the slow worker
            # exits; another service must not take over the job root or unlink
            # a socket that may have been replaced by its successor.
            return
        self._server_thread = None
        self._worker_thread = None
        guard = self._socket_guard
        try:
            if self._socket_identity is not None and self.socket_path.exists() and self.socket_path.is_socket():
                info = self.socket_path.lstat()
                if (info.st_dev, info.st_ino) == self._socket_identity:
                    self.socket_path.unlink()
        except OSError:
            pass
        self._socket_identity = None
        self._socket_guard = None
        if guard is not None:
            try:
                guard.close()
            except OSError:
                pass
        self.store.release_worker_lock()

    def _schedule(self, operation_id: str, *, delay: float = 0.0) -> None:
        with self._condition:
            if operation_id in self._queued:
                return
            self._queued.add(operation_id)
            self._queue.append((time.monotonic() + max(0.0, delay), operation_id))
            self._queue.sort()
            self._condition.notify_all()

    def _next_job(self) -> str | None:
        with self._condition:
            while not self._stop.is_set():
                if not self._queue:
                    self._condition.wait(0.25)
                    continue
                due, operation_id = self._queue[0]
                wait = due - time.monotonic()
                if wait > 0:
                    self._condition.wait(min(wait, 0.25))
                    continue
                self._queue.pop(0)
                self._queued.discard(operation_id)
                return operation_id
        return None

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            operation_id = self._next_job()
            if operation_id is None:
                continue
            try:
                self._process(operation_id)
            except (OSError, ReleaseError, ValueError, TypeError) as exc:
                try:
                    code = getattr(exc, "code", "CONFIG_EFFECT_UNKNOWN")
                    if code not in REASON_CODES:
                        code = "CONFIG_EFFECT_UNKNOWN"
                    job = self.store.load_job(operation_id)
                    effect_started = (
                        type(job.get("generation")) is int
                        or job.get("host_phase") in {"staged-off", "shadow-reload", "active", "asset-update"}
                        or job.get("stage")
                        in {
                            OnboardingStage.APPLYING_CATALOG.value,
                            OnboardingStage.VERIFYING_JAVA.value,
                            OnboardingStage.ACTIVATING.value,
                            OnboardingStage.REGISTERING.value,
                            OnboardingStage.ENDING_MAINTENANCE.value,
                        }
                    )
                    status = (
                        OnboardingStatus.NEEDS_ATTENTION.value
                        if code == "ACTOR_NOT_AUTHORIZED" and effect_started
                        else OnboardingStatus.FAILED.value
                        if code == "ACTOR_NOT_AUTHORIZED"
                        else OnboardingStatus.NEEDS_ATTENTION.value
                    )
                    self.store.update_job(
                        operation_id,
                        status=status,
                        stage=OnboardingStage.FAILED.value if status == "FAILED" else OnboardingStage.NEEDS_ATTENTION.value,
                        reason_code=code,
                        interrupted_stage=job.get("stage"),
                        interrupted_phase=job.get("host_phase"),
                    )
                    self.store.append_journal(operation_id, {"event": "WORKER_EXCEPTION", "status": status, "reason_code": code})
                except ReleaseError:
                    pass

    def _process(self, operation_id: str, *, confirm: bool = False) -> None:
        job = self.store.load_job(operation_id)
        if job.get("status") in TERMINAL_STATUSES:
            return
        credentials = self.store.load_credentials(operation_id)
        context = ExecutionContext(self.store, operation_id)
        confirm = confirm or job.get("confirm_requested") is True
        if confirm:
            if job.get("confirm_requested") is True:
                self.store.update_job(operation_id, confirm_requested=False)
            result = self.adapter.confirm(job, credentials, context)
        else:
            result = self.adapter.execute(job, credentials, context)
        if not isinstance(result, AdapterResult):
            result = AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIG_EFFECT_UNKNOWN")
        reason = result.reason_code if result.reason_code in REASON_CODES else "CONFIG_EFFECT_UNKNOWN"
        fields = dict(result.fields)
        if result.status == "PASS":
            context.transition(status=OnboardingStatus.COMPLETED.value, stage=OnboardingStage.COMPLETED.value, reason_code="NONE", **fields)
            if result.clear_credentials:
                self.store.clear_credentials(operation_id)
            return
        if result.status == "WAITING":
            context.transition(
                status=OnboardingStatus.WAITING_FOR_IDLE.value,
                stage=result.stage,
                reason_code=reason,
                confirm_requested=confirm and reason != "NONE",
                **fields,
            )
            self._schedule(operation_id, delay=result.retry_after_seconds if result.retry_after_seconds is not None else self.poll_interval)
            return
        if result.status == "FAILED":
            context.transition(status=OnboardingStatus.FAILED.value, stage=result.stage, reason_code=reason, **fields)
            if result.clear_credentials:
                self.store.clear_credentials(operation_id)
            return
        context.transition(status=OnboardingStatus.NEEDS_ATTENTION.value, stage=result.stage, reason_code=reason, **fields)

    def _dispatch(self, request: Mapping[str, Any]) -> dict[str, Any]:
        action = request.get("action")
        if (
            type(request.get("version")) is not int or request.get("version") != PROTOCOL_VERSION
            or not isinstance(action, str) or action not in RPC_ACTIONS
        ):
            raise _error("PROTOCOL_INVALID")
        if set(request) != set(RPC_REQUEST_FIELDS[action]):
            raise _error("PROTOCOL_INVALID")
        operation_id = _canonical_uuid(request.get("operation_id"), allow_none=action == "status")
        if action == "status" and operation_id is None:
            result = {
                "version": PROTOCOL_VERSION,
                "ok": True,
                "action": "status",
                "status": "OK",
                "backend_reachable": True,
            }
            capability = getattr(self.adapter, "capability_projection", None)
            if callable(capability):
                try:
                    projection = capability()
                    if not isinstance(projection, Mapping):
                        raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                    allowed = {
                        "available",
                        "reason_code",
                        "certificate_policy",
                        "certificate_exception_approval",
                        "company_test_rdp_certificate_exception_enabled",
                        "source_version_marker",
                        "configuration_identity",
                    }
                    if set(projection) - allowed:
                        raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                    result.update(dict(projection))
                except (OSError, ReleaseError, TypeError, ValueError, KeyError):
                    result.update(
                        {
                            "available": False,
                            "reason_code": "HOST_SOURCE_MISMATCH",
                        }
                    )
            return result
        assert operation_id is not None
        if action == "network":
            check = getattr(self.adapter, "network_result", None)
            if not callable(check):
                raise OnboardingSecurityError("HOST_UNAVAILABLE")
            result, peers = check(request, self.store)
            return {"version": PROTOCOL_VERSION, "action": action, "operation_id": operation_id,
                    "ok": True, "result": result, "peers": peers}
        if action == "connection":
            projection = getattr(self.adapter, "connection_projection", None)
            if not callable(projection):
                raise OnboardingSecurityError("HOST_UNAVAILABLE")
            values = projection({**request, "instance_id": operation_id}, self.store)
            allowed = {"hostname", "port", "username", "domain", "revision"}
            if not isinstance(values, Mapping) or set(values) != allowed:
                raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
            return {
                "version": PROTOCOL_VERSION, "action": action, "operation_id": operation_id,
                "ok": True, **values,
            }
        if action == "submit":
            credentials = validate_credentials(request.get("credentials"))
            existing = self.store.existing_replay(operation_id, credentials)
            if existing is not None:
                # Every replay is HMAC-checked first.  It returns the durable
                # root state as-is; submit never re-authorizes or advances an
                # UNKNOWN/NEEDS_ATTENTION operation.
                job, replay = existing, True
                if job.get("status") in {"QUEUED", "WAITING_FOR_IDLE", "APPLYING", "REGISTERING"}:
                    self._schedule(operation_id)
            else:
                preflight = getattr(self.adapter, "authorize_submission", None)
                if not callable(preflight):
                    raise OnboardingSecurityError("HOST_UNAVAILABLE")
                rejected_edit = None
                authorization = None
                try:
                    if "revision" in credentials:
                        authorization = preflight(operation_id, credentials, revision_store=self.store)
                    else:
                        authorization = preflight(operation_id, credentials)
                except OnboardingEffectUnknown as failure:
                    if "revision" not in credentials or failure.code not in _EDIT_REJECTION_CODES:
                        raise
                    rejected_edit = failure.code
                frozen_policy = None
                if isinstance(authorization, Mapping):
                    frozen_policy = authorization.get("authorization")
                job, replay = self.store.create_or_replay(
                    operation_id, credentials, frozen_policy=frozen_policy, rejected_edit=rejected_edit
                )
                if job.get("status") in {"QUEUED", "WAITING_FOR_IDLE", "APPLYING", "REGISTERING"}:
                    self._schedule(operation_id)
            if job.get("credentials_received") is False:
                if (
                    job.get("status") != "FAILED" or job.get("stage") != "FAILED"
                    or job.get("sequence") != 1 or job.get("reason_code") not in _EDIT_REJECTION_CODES
                ):
                    raise OnboardingSecurityError("HOST_SOURCE_MISMATCH")
                return {
                    "version": PROTOCOL_VERSION, "ok": True, "action": "submit",
                    "operation_id": operation_id, "accepted": False, "credentials_received": False,
                    "sequence": 1, "status": "FAILED", "stage": "FAILED",
                    "reason_code": job["reason_code"],
                }
            return {
                "version": PROTOCOL_VERSION,
                "ok": True,
                "action": "submit",
                "accepted": True,
                "operation_id": operation_id,
                "status": job.get("status", "QUEUED"),
                "stage": job.get("stage", "ACCEPTED"),
                "reason_code": job.get("reason_code", "NONE"),
                "sequence": job.get("sequence", 0),
                "credentials_received": True,
                **({"replayed": True} if replay else {}),
            }
        if action == "status":
            job = self.store.load_job(operation_id)
            return {"version": PROTOCOL_VERSION, "ok": True, "action": "status", **_public_projection(job), "backend_reachable": True}
        try:
            job = self.store.load_job(operation_id)
        except ReleaseError as error:
            if (action != "resolve-input" or error.code != "OPERATION_NOT_FOUND"
                    or self.store.asset_store is None):
                raise
            job = self.store.confirm_missing_input(operation_id, self.adapter.cli)
        if action == "resolve-input":
            return {"version": PROTOCOL_VERSION, "ok": True, "action": action,
                    **_public_projection(job)}
        if job.get("reason_code") == "INPUT_NOT_RECEIVED":
            raise _error("OPERATION_NOT_FOUND")
        resume_stage = job.get("stage")
        if (
            resume_stage == OnboardingStage.NEEDS_ATTENTION.value
            and job.get("interrupted_phase") == job.get("host_phase")
            and isinstance(job.get("interrupted_stage"), str)
        ):
            resume_stage = job["interrupted_stage"]
        resume_status = job.get("status")
        if (
            action == "confirm"
            and job.get("status") == OnboardingStatus.FAILED.value
            and job.get("reason_code") == "ACTOR_NOT_AUTHORIZED"
            and (
                type(job.get("generation")) is int
                or job.get("host_phase") in {"staged-off", "shadow-reload", "active"}
            )
        ):
            job = self.store.update_job(
                operation_id,
                status=OnboardingStatus.NEEDS_ATTENTION.value,
                stage=OnboardingStage.NEEDS_ATTENTION.value,
                reason_code="ACTOR_NOT_AUTHORIZED",
            )
        if job.get("status") != OnboardingStatus.NEEDS_ATTENTION.value:
            return {"version": PROTOCOL_VERSION, "ok": True, "action": "confirm", "operation_id": operation_id, "status": job.get("status"), "stage": job.get("stage"), "reason_code": job.get("reason_code", "NONE"), "sequence": job.get("sequence", 0)}
        # Confirmation is deliberately synchronous only for the short durable
        # transition; the actual adapter confirm runs on the one worker.
        with self._condition:
            # Mark as queued only after the original job remains immutable and
            # the worker owns the continuation.  No effects are replayed here.
            job = self.store.update_job(
                operation_id,
                status=OnboardingStatus.QUEUED.value,
                stage=OnboardingStage.ACCEPTED.value,
                reason_code="CONFIRMATION_REQUIRED",
                confirm_requested=True,
                confirm_resume_stage=resume_stage,
                confirm_resume_status=resume_status,
            )
            self.store.append_journal(operation_id, {"event": "CONFIRM_QUEUED", "status": "QUEUED", "stage": "ACCEPTED"})
            self._schedule(operation_id)
        return {"version": PROTOCOL_VERSION, "ok": True, "action": "confirm", "operation_id": operation_id, "status": job["status"], "stage": job["stage"], "reason_code": "NONE", "sequence": job["sequence"]}

    def _handle_connection(self, connection: socket.socket) -> None:
        try:
            connection.settimeout(RPC_TIMEOUT_SECONDS)
            try:
                peer = read_socket_peer(connection)
                self.peer_verifier.verify(peer)
            except OnboardingSecurityError as exc:
                _send_frame(connection, {"version": PROTOCOL_VERSION, "ok": False, "code": exc.code})
                return
            try:
                request = parse_json_frame(_read_frame(connection))
                response = self._dispatch(request)
            except ReleaseError as exc:
                response = {"version": PROTOCOL_VERSION, "ok": False, "code": exc.code}
            _send_frame(connection, response)
        except (OSError, ReleaseError):
            try:
                _send_frame(connection, {"version": PROTOCOL_VERSION, "ok": False, "code": "PROTOCOL_INVALID"})
            except OSError:
                pass
        finally:
            connection.close()

    def _server_loop(self) -> None:
        listener = self._listener
        if listener is None:
            return
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([listener], [], [], 0.25)
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                connection, _ = listener.accept()
            except OSError:
                continue
            if not self._connections.acquire(blocking=False):
                connection.close()
                continue
            thread = threading.Thread(target=self._connection_wrapper, args=(connection,), daemon=True)
            thread.start()

    def _connection_wrapper(self, connection: socket.socket) -> None:
        try:
            self._handle_connection(connection)
        finally:
            self._connections.release()

    def request(self, payload: Mapping[str, Any], *, timeout: float = RPC_TIMEOUT_SECONDS) -> dict[str, Any]:
        """Client helper used by the API integration and local tests."""

        if os.name != "posix":
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(timeout)
            connection.connect(str(self.socket_path))
            connection.sendall(encode_json_frame(payload))
            return parse_json_frame(_read_frame(connection))
        finally:
            connection.close()


class OnboardingSocketClient:
    def __init__(self, socket_path: Path):
        self.socket_path = Path(socket_path)

    def request(self, payload: Mapping[str, Any], *, timeout: float = RPC_TIMEOUT_SECONDS) -> dict[str, Any]:
        if os.name != "posix":
            raise OnboardingSecurityError("HOST_IDENTITY_UNAVAILABLE")
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(timeout)
            connection.connect(str(self.socket_path))
            connection.sendall(encode_json_frame(payload))
            return parse_json_frame(_read_frame(connection))
        finally:
            connection.close()


# Stable descriptive aliases for the installer and local integration harness.
OnboardingService = OnboardingHostService
OnboardingRpcServer = OnboardingHostService
OnboardingClient = OnboardingSocketClient


__all__ = [
    "AdapterResult",
    "ApiContainerIdentity",
    "DockerApiIdentityProvider",
    "ExecutionContext",
    "FixedDomainCli",
    "JobStore",
    "OnboardingAdapter",
    "OnboardingHostService",
    "OnboardingService",
    "OnboardingRpcServer",
    "OnboardingMode",
    "OnboardingStage",
    "OnboardingStatus",
    "OnboardingSocketClient",
    "OnboardingClient",
    "PeerCredentials",
    "PeerIdentityVerifier",
    "ProcPeerIdentityVerifier",
    "ProductionOnboardingAdapter",
    "encode_json_frame",
    "parse_json_frame",
    "read_socket_peer",
    "validate_credentials",
]
