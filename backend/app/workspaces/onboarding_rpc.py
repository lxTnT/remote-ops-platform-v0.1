"""Bounded stdlib Unix-socket client for the FE-013D host service.

The API process may hold credentials only for the short request.  This client
does not persist, log, or include them in exceptions.  The host owns peer
identity, private job storage and the long-running worker.
"""

from __future__ import annotations

import json
import re
import socket
import time
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from app.core.config import Settings
from app.onboarding_contract import (
    CERTIFICATE_EXCEPTION_APPROVAL,
    MAX_REQUEST_BYTES,
    PROTOCOL_VERSION,
    PUBLIC_CERTIFICATE_POLICIES,
    PUBLIC_STATUSES,
    REASON_CODES,
    RPC_ACTIONS,
    RPC_REQUEST_FIELDS,
    OnboardingStage,
)


class OnboardingRpcError(Exception):
    """A stable, secret-free reason from the bounded RPC boundary."""

    def __init__(self, code: str = "HOST_UNAVAILABLE") -> None:
        super().__init__(code)
        self.code = code


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object member")
        result[key] = value
    return result


def _safe_operation_id(operation_id: UUID | None) -> str | None:
    if operation_id is None:
        return None
    text = str(operation_id)
    if str(UUID(text)) != text:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    return text


def _safe_json(raw: bytes) -> dict[str, Any]:
    if not raw or len(raw) > MAX_REQUEST_BYTES:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (UnicodeError, ValueError, TypeError):
        raise OnboardingRpcError("PROTOCOL_INVALID") from None
    if not isinstance(value, dict):
        raise OnboardingRpcError("PROTOCOL_INVALID")
    if any(key in value for key in ("password", "credentials", "secret", "token")):
        raise OnboardingRpcError("PROTOCOL_INVALID")
    return value


def _validate_response(
    action: str, operation_id: UUID | None, response: dict[str, Any]
) -> dict[str, Any]:
    """Validate the finite v1 response before exposing it to domain code."""

    if type(response.get("version")) is not int or response["version"] != PROTOCOL_VERSION:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    if type(response.get("ok")) is not bool:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    if not response["ok"]:
        code = response.get("code")
        if not isinstance(code, str) or code not in REASON_CODES or code == "INPUT_NOT_RECEIVED":
            code = "PROTOCOL_INVALID"
        raise OnboardingRpcError(code)
    if response.get("action") != action:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    expected_operation_id = str(operation_id) if operation_id is not None else None
    if response.get("operation_id") != expected_operation_id:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    if action == "network":
        if operation_id is None or set(response) != {
            "version", "action", "operation_id", "ok", "result", "peers"
        } or response["result"] not in (
            "READY", "RDP_NOT_READY", "ADDRESS_INVALID", "ADDRESS_CONFLICT"
        ):
            raise OnboardingRpcError("PROTOCOL_INVALID")
        peers = response["peers"]
        if (not isinstance(peers, list) or len(peers) > 64
                or any(not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,255}", cid)
                       for cid in peers)
                or peers != sorted(set(peers))
                or (peers and response["result"] != "ADDRESS_CONFLICT")):
            raise OnboardingRpcError("PROTOCOL_INVALID")
        return response
    if action == "connection":
        if operation_id is None or set(response) != {
            "version", "action", "operation_id", "ok", "hostname", "port",
            "username", "domain", "revision",
        }:
            raise OnboardingRpcError("PROTOCOL_INVALID")
        for key in ("hostname", "username", "domain"):
            value = response[key]
            if key == "domain" and value is None:
                continue
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 255
                or any(char in value for char in "\r\n\x00")
            ):
                raise OnboardingRpcError("PROTOCOL_INVALID")
        if (
            type(response["port"]) is not int
            or not 1 <= response["port"] <= 65535
            or not isinstance(response["revision"], str)
            or not re.fullmatch("[0-9a-f]{64}", response["revision"])
        ):
            raise OnboardingRpcError("PROTOCOL_INVALID")
        return response
    if action == "status" and operation_id is None:
        if response.get("status") != "OK" or type(response.get("backend_reachable")) is not bool:
            raise OnboardingRpcError("PROTOCOL_INVALID")
        _validate_capability_projection(response)
        return response
    status = response.get("status")
    stage = response.get("stage")
    reason_code = response.get("reason_code")
    sequence = response.get("sequence")
    if (
        status not in PUBLIC_STATUSES
        or stage not in {item.value for item in OnboardingStage}
        or not isinstance(reason_code, str)
        or reason_code not in REASON_CODES
        or type(sequence) is not int
        or sequence < 0
    ):
        raise OnboardingRpcError("PROTOCOL_INVALID")
    if reason_code == "INPUT_NOT_RECEIVED":
        fields = {
            "version", "ok", "operation_id", "action", "status", "stage",
            "reason_code", "sequence", "credentials_received",
        }
        if action == "status":
            fields.add("backend_reachable")
        if (
            action not in {"status", "resolve-input"}
            or operation_id is None
            or set(response) != fields
            or status != "FAILED"
            or stage != "FAILED"
            or sequence != 1
            or response.get("credentials_received") is not False
            or (action == "status" and response.get("backend_reachable") is not True)
        ):
            raise OnboardingRpcError("PROTOCOL_INVALID")
    if action == "submit" and response.get("accepted") is False:
        if (
            response.get("credentials_received") is not False
            or sequence != 1
            or status != "FAILED"
            or stage != "FAILED"
            or reason_code not in {"TARGET_CHANGED", "SOURCE_CHANGED"}
        ):
            raise OnboardingRpcError("PROTOCOL_INVALID")
        return response
    if action == "submit" and (
        response.get("accepted") is not True
        or response.get("credentials_received") is not True
    ):
        raise OnboardingRpcError("PROTOCOL_INVALID")
    if action == "status" and type(response.get("backend_reachable")) is not bool:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    return response


def _validate_capability_projection(response: dict[str, Any]) -> None:
    """Validate optional non-secret site-policy fields from the root peer."""

    if "certificate_policy" in response:
        policy = response.get("certificate_policy")
        if policy not in PUBLIC_CERTIFICATE_POLICIES:
            raise OnboardingRpcError("PROTOCOL_INVALID")
        approval = response.get("certificate_exception_approval")
        if policy == "COMPANY_TEST_VM_EXCEPTION":
            if approval != CERTIFICATE_EXCEPTION_APPROVAL:
                raise OnboardingRpcError("PROTOCOL_INVALID")
        elif approval is not None:
            raise OnboardingRpcError("PROTOCOL_INVALID")
    if "company_test_rdp_certificate_exception_enabled" in response and type(
        response.get("company_test_rdp_certificate_exception_enabled")
    ) is not bool:
        raise OnboardingRpcError("PROTOCOL_INVALID")
    marker = response.get("source_version_marker")
    if marker is not None:
        try:
            if not isinstance(marker, str) or str(UUID(marker)) != marker:
                raise ValueError
        except (ValueError, AttributeError):
            raise OnboardingRpcError("PROTOCOL_INVALID") from None
    identity = response.get("configuration_identity")
    if identity is not None and (
        not isinstance(identity, str)
        or len(identity) != 64
        or any(character not in "0123456789abcdef" for character in identity)
    ):
        raise OnboardingRpcError("PROTOCOL_INVALID")


class OnboardingRpcClient:
    """One short request to the verified host Unix socket."""

    def __init__(self, settings: Settings) -> None:
        self._enabled = bool(
            settings.resource_onboarding_enabled and settings.resource_onboarding_socket_path
        )
        self._socket_path = settings.resource_onboarding_socket_path
        self._timeout = settings.resource_onboarding_rpc_timeout_seconds

    @property
    def enabled(self) -> bool:
        return self._enabled

    def capabilities(self) -> dict[str, Any]:
        if not self._enabled:
            return {"available": False, "reason_code": "FEATURE_DISABLED"}
        return self._request("status", None)

    def submit(self, operation_id: UUID, credentials: Mapping[str, Any]) -> dict[str, Any]:
        return self._request("submit", operation_id, credentials=dict(credentials))

    def connection(
        self, instance_id: UUID, connection_id: str, proxmox_node: str, proxmox_vm_id: int
    ) -> dict[str, Any]:
        return self._request(
            "connection",
            instance_id,
            target={
                "connection_id": connection_id,
                "proxmox_node": proxmox_node,
                "proxmox_vm_id": proxmox_vm_id,
            },
        )

    def network(self, instance_id: UUID, connection: str, node: str, vm_id: int, ipv4: str,
                verified: tuple[str, ...] = (), *, deadline: float) -> tuple[str, tuple[str, ...]]:
        self._network_deadline = deadline
        result = self._request("network", instance_id, target={
            "connection_id": connection, "proxmox_node": node, "proxmox_vm_id": vm_id,
            "observed_ipv4": ipv4, "verified_peers": list(verified),
        })
        return result["result"], tuple(result["peers"])

    def status(self, operation_id: UUID) -> dict[str, Any]:
        return self._request("status", operation_id)

    def confirm(self, operation_id: UUID) -> dict[str, Any]:
        return self._request("confirm", operation_id)

    def resolve_input(self, operation_id: UUID) -> dict[str, Any]:
        return self._request("resolve-input", operation_id)

    def _request(
        self,
        action: str,
        operation_id: UUID | None,
        *,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if action not in RPC_ACTIONS:
            raise OnboardingRpcError("PROTOCOL_INVALID")
        if not self._enabled or not self._socket_path:
            raise OnboardingRpcError("HOST_UNAVAILABLE")
        payload: dict[str, Any] = {
            "version": PROTOCOL_VERSION,
            "action": action,
            "operation_id": _safe_operation_id(operation_id),
        }
        if action == "submit":
            if credentials is None:
                raise OnboardingRpcError("PROTOCOL_INVALID")
            payload["credentials"] = dict(credentials)
        elif action in ("connection", "network") and target is not None:
            payload.update(target)
        expected = RPC_REQUEST_FIELDS[action]
        if set(payload) != set(expected):
            raise OnboardingRpcError("PROTOCOL_INVALID")
        try:
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8") + b"\n"
        except (TypeError, ValueError, UnicodeError):
            raise OnboardingRpcError("PROTOCOL_INVALID") from None
        if len(encoded) > MAX_REQUEST_BYTES:
            raise OnboardingRpcError("PROTOCOL_INVALID")

        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                def remaining() -> float:
                    if action != "network":
                        return self._timeout
                    budget = min(self._timeout, self._network_deadline - time.monotonic())
                    if budget <= 0:
                        raise TimeoutError
                    return budget

                channel.settimeout(remaining())
                channel.connect(self._socket_path)
                channel.sendall(encoded)
                received = bytearray()
                while len(received) <= MAX_REQUEST_BYTES:
                    channel.settimeout(remaining())
                    chunk = channel.recv(min(4096, MAX_REQUEST_BYTES + 1 - len(received)))
                    if not chunk:
                        break
                    received.extend(chunk)
                    if b"\n" in chunk:
                        break
        except OSError:
            raise OnboardingRpcError("HOST_UNAVAILABLE") from None
        if b"\n" not in received:
            raise OnboardingRpcError("PROTOCOL_INVALID")
        frame, trailing = bytes(received).split(b"\n", 1)
        if trailing.strip():
            raise OnboardingRpcError("PROTOCOL_INVALID")
        return _validate_response(action, operation_id, _safe_json(frame))


__all__ = ["OnboardingRpcClient", "OnboardingRpcError"]
