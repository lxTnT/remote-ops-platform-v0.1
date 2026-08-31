"""FE012-04 isolated companion handoff/redeem service.

This service is POC-only.  It is deliberately dependency-free and runs behind
TLS in the isolated Compose project.  It issues one-time synthetic browser
grants, redeems them into an opaque pre-created transfer directory, accepts
structured audit events, and exposes a kill-switch/policy seam.  It never
returns target credentials or raw target identifiers to the browser.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import ssl
import stat
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

MAX_BODY_BYTES = 64 * 1024
GRANT_TTL_SECONDS = 60
ACTIVITY_REPORT_TTL_SECONDS = 15
ACTIVITY_MAX_REPORTS = 256
POLICIES = frozenset({"NO_FILE", "UPLOAD_ONLY", "DOWNLOAD_ONLY", "BOTH"})
COOKIE_TICKET = "remote_ops_guacamole_ticket"
COOKIE_SESSION = "remote_ops_browser_session"
LEASE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
LEASE_ID_PATTERN = re.compile(r"^poc-lease-[0-9a-f]{16}$")
LEASE_MARKER = ".poc-lease-claimed"
CONTROL_CHARS = frozenset(chr(value) for value in range(32)) | {chr(127)}
_UNSET = object()


class CompanionError(RuntimeError):
    """A safe, fixed response error from the companion contract."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise CompanionError(400, f"INVALID_{field.upper()}")
    value = value.strip()
    if not value or any(character in CONTROL_CHARS for character in value):
        raise CompanionError(400, f"INVALID_{field.upper()}")
    return value


def _required_lease_id(value: Any) -> str:
    lease_id = _required_text(value, "lease_id")
    if LEASE_ID_PATTERN.fullmatch(lease_id) is None:
        raise CompanionError(400, "INVALID_LEASE_ID")
    return lease_id


def _secure_real_path(path: Path, label: str, *, directory: bool) -> Path:
    requested = Path(os.path.abspath(str(path)))
    if requested.is_symlink():
        raise CompanionError(500, f"{label.upper()}_SYMLINK")
    path = requested.resolve(strict=True)
    if path != requested:
        raise CompanionError(500, f"{label.upper()}_SYMLINK")
    if directory and not path.is_dir():
        raise CompanionError(500, f"{label.upper()}_NOT_DIRECTORY")
    if not directory and not path.is_file():
        raise CompanionError(500, f"{label.upper()}_NOT_FILE")
    return path


def _contained(root: Path, path: Path, label: str) -> Path:
    root = _secure_real_path(root, "runtime_root", directory=True)
    requested = Path(os.path.abspath(str(path)))
    if requested.is_symlink():
        raise CompanionError(500, f"{label.upper()}_SYMLINK")
    if requested.exists():
        candidate = requested.resolve(strict=True)
        if candidate != requested:
            raise CompanionError(500, f"{label.upper()}_SYMLINK")
    else:
        parent = _secure_real_path(requested.parent, f"{label}_parent", directory=True)
        candidate = parent / requested.name
    if not candidate.is_relative_to(root):
        raise CompanionError(500, f"{label.upper()}_OUTSIDE_RUNTIME")
    return candidate


class CompanionState:
    """Thread-safe state for synthetic grants, policy and audit output."""

    def __init__(
        self,
        *,
        runtime_root: Path,
        transfer_root: Path,
        audit_path: Path,
        redeem_secret: str,
        activity_secret: str,
        guacd_uid: int = 1000,
        guacd_gid: int = 1000,
        policy: str = "BOTH",
    ) -> None:
        self.runtime_root = _secure_real_path(runtime_root, "runtime_root", directory=True)
        self.transfer_root = _contained(self.runtime_root, transfer_root, "transfer_root")
        self.transfer_root = _secure_real_path(self.transfer_root, "transfer_root", directory=True)
        transfer_stat = os.stat(self.transfer_root, follow_symlinks=False)
        self._transfer_identity = (transfer_stat.st_dev, transfer_stat.st_ino)
        transfer_mode = stat.S_IMODE(transfer_stat.st_mode)
        if os.name != "nt" and (transfer_mode != 0o555 or transfer_stat.st_uid != 0):
            raise CompanionError(500, "TRANSFER_ROOT_PARENT_WRITABLE")
        # prepare/preflight enforce root ownership and mode on the immutable
        # parent; the companion runs as the configured guacd UID and writes
        # only inside its already-owned lease children.
        self.audit_path = _contained(self.runtime_root, audit_path, "audit_path")
        if not self.audit_path.parent.is_dir() or self.audit_path.parent.is_symlink():
            raise CompanionError(500, "AUDIT_PARENT_UNAVAILABLE")
        if self.audit_path.is_symlink():
            raise CompanionError(500, "AUDIT_PATH_SYMLINK")
        self.redeem_secret = _required_text(redeem_secret, "redeem_secret")
        self.activity_secret = _required_text(activity_secret, "activity_secret")
        if (
            not isinstance(guacd_uid, int)
            or isinstance(guacd_uid, bool)
            or guacd_uid <= 0
            or guacd_uid > 2147483647
        ):
            raise CompanionError(500, "INVALID_GUACD_UID")
        if (
            not isinstance(guacd_gid, int)
            or isinstance(guacd_gid, bool)
            or guacd_gid <= 0
            or guacd_gid > 2147483647
        ):
            raise CompanionError(500, "INVALID_GUACD_GID")
        if policy not in POLICIES:
            raise CompanionError(500, "INVALID_POLICY")
        self.guacd_uid = guacd_uid
        self.guacd_gid = guacd_gid
        self._policy = policy
        # The control-plane field is deliberately named from the safety
        # perspective.  A true kill switch means transfers are disabled;
        # there is no ambiguous "enabled" state at the HTTP boundary.
        self._kill_switch_enabled = False
        self._grants: dict[str, dict[str, Any]] = {}
        self._leases: dict[str, Path] = {}
        self._activity: dict[str, dict[str, int | float]] = {}
        self._lease_pool = self._discover_lease_pool()
        self._lock = threading.RLock()
        flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        self._audit_fd = os.open(str(self.audit_path), flags | nofollow, 0o660)
        self._audit_file = os.fdopen(self._audit_fd, "a", encoding="utf-8", newline="")

    def close(self) -> None:
        with self._lock:
            self._audit_file.close()

    def _discover_lease_pool(self) -> tuple[Path, ...]:
        try:
            children = sorted(self.transfer_root.iterdir(), key=lambda item: item.name)
        except OSError as error:
            raise CompanionError(500, "LEASE_POOL_UNAVAILABLE") from error
        pool: list[Path] = []
        for child in children:
            if child.name == ".keep":
                if child.is_symlink() or not child.is_file():
                    raise CompanionError(500, "LEASE_DIRECTORY_NOT_REAL")
                continue
            if not LEASE_PATTERN.fullmatch(child.name):
                raise CompanionError(500, "LEASE_DIRECTORY_NAME_INVALID")
            if child.is_symlink() or not child.is_dir():
                raise CompanionError(500, "LEASE_DIRECTORY_NOT_REAL")
            mode = stat.S_IMODE(os.stat(child, follow_symlinks=False).st_mode)
            if os.name != "nt" and mode != 0o750:
                raise CompanionError(500, "LEASE_DIRECTORY_MODE_INVALID")
            metadata = child.stat()
            if os.name != "nt" and (
                metadata.st_uid != self.guacd_uid or metadata.st_gid != self.guacd_gid
            ):
                raise CompanionError(500, "LEASE_DIRECTORY_OWNER_INVALID")
            pool.append(child)
        if not pool:
            raise CompanionError(500, "LEASE_POOL_EMPTY")
        return tuple(pool)

    @property
    def policy(self) -> str:
        with self._lock:
            return self._policy

    @property
    def kill_switch_enabled(self) -> bool:
        with self._lock:
            return self._kill_switch_enabled

    @property
    def transfer_enabled(self) -> bool:
        with self._lock:
            return not self._kill_switch_enabled

    def issue_handoff(self) -> tuple[str, str]:
        ticket = secrets.token_urlsafe(24)
        session = secrets.token_urlsafe(24)
        with self._lock:
            self._grants[ticket] = {
                "session": session,
                "created": time.monotonic(),
                "redeemed": False,
            }
        return ticket, session

    def set_policy(self, policy: str) -> str:
        if policy not in POLICIES:
            raise CompanionError(400, "INVALID_POLICY")
        with self._lock:
            self._policy = policy
            return self._policy

    def set_kill_switch_enabled(self, enabled: bool) -> bool:
        if not isinstance(enabled, bool):
            raise CompanionError(400, "INVALID_KILL_SWITCH_ENABLED")
        with self._lock:
            self._kill_switch_enabled = enabled
            return self._kill_switch_enabled

    def redeem(self, ticket: str, browser_session: str) -> dict[str, Any]:
        ticket = _required_text(ticket, "ticket")
        browser_session = _required_text(browser_session, "browser_session")
        with self._lock:
            if not self.transfer_enabled:
                raise CompanionError(409, "GLOBAL_TRANSFER_DISABLED")
            grant = self._grants.get(ticket)
            if grant is None or not hmac.compare_digest(grant["session"], browser_session):
                raise CompanionError(401, "REDEEM_GRANT_INVALID")
            if grant["redeemed"] or time.monotonic() - grant["created"] > GRANT_TTL_SECONDS:
                raise CompanionError(409, "REDEEM_GRANT_USED_OR_EXPIRED")
            lease_id = "poc-lease-" + hashlib.sha256(ticket.encode()).hexdigest()[:16]
            lease_name, lease_path = self._claim_lease(lease_id)
            grant["redeemed"] = True
            grant["lease_id"] = lease_id
            grant["lease_path"] = lease_path
            self._leases[lease_id] = lease_path
            upload = self._policy in {"UPLOAD_ONLY", "BOTH"}
            download = self._policy in {"DOWNLOAD_ONLY", "BOTH"}
            return {
                "connectionId": "poc-connection",
                "leaseId": lease_id,
                "launchReference": "poc-launch-" + secrets.token_hex(8),
                "operation": "INITIAL_REDEEM",
                "expiresAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + GRANT_TTL_SECONDS)),
                "policy": self._policy,
                "uploadEnabled": upload,
                "downloadEnabled": download,
                "driveName": "RemoteOps 文件中转",
                "drivePath": "/transfer/" + lease_name,
                "createDrivePath": True,
            }

    def record_activity(self, reports: Any) -> dict[str, Any]:
        """Accept only extension-originated, monotonic live activity reports."""
        if not isinstance(reports, list) or len(reports) > ACTIVITY_MAX_REPORTS:
            raise CompanionError(400, "ACTIVITY_REPORTS_INVALID")
        normalized: list[tuple[str, int, int, int]] = []
        expected = {"leaseId", "activeTransferCount", "rdpSocketCount", "sequence"}
        for report in reports:
            if not isinstance(report, dict) or set(report) != expected:
                raise CompanionError(400, "ACTIVITY_REPORT_FIELDS_INVALID")
            lease_id = _required_lease_id(report.get("leaseId"))
            counts: list[int] = []
            for field, maximum in (
                ("activeTransferCount", 1024),
                ("rdpSocketCount", 1024),
                ("sequence", 2**63 - 1),
            ):
                value = report.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise CompanionError(400, f"ACTIVITY_{field.upper()}_INVALID")
                if value > maximum:
                    raise CompanionError(413, f"ACTIVITY_{field.upper()}_TOO_LARGE")
                counts.append(value)
            normalized.append((lease_id, counts[0], counts[1], counts[2]))
        ignored: list[str] = []
        with self._lock:
            for lease_id, active_count, rdp_count, sequence in normalized:
                if lease_id not in self._leases:
                    # A Java monitor can briefly retain a closed protocol
                    # object while the companion has already removed its
                    # lease. Ignore that stale source without creating a new
                    # lease or any trusted activity state.
                    if lease_id not in ignored:
                        ignored.append(lease_id)
                    continue
                previous = self._activity.get(lease_id)
                if previous is not None:
                    previous_sequence = int(previous["sequence"])
                    if sequence < previous_sequence:
                        raise CompanionError(409, "ACTIVITY_REPORT_REPLAYED")
                    if sequence == previous_sequence and (
                        int(previous["activeTransferCount"]) != active_count
                        or int(previous["rdpSocketCount"]) != rdp_count
                    ):
                        raise CompanionError(409, "ACTIVITY_REPORT_REPLAYED")
                self._activity[lease_id] = {
                    "activeTransferCount": active_count,
                    "rdpSocketCount": rdp_count,
                    "sequence": sequence,
                    "receivedAt": time.monotonic(),
                }
        return {"accepted": True, "ignored": ignored}

    def activity_status(self, lease_id: Any) -> dict[str, Any]:
        lease_id = _required_lease_id(lease_id)
        with self._lock:
            if lease_id not in self._leases:
                raise CompanionError(404, "LEASE_NOT_FOUND")
            report = self._activity.get(lease_id)
            if report is None:
                return {
                    "leaseId": lease_id,
                    "trusted": False,
                    "activeTransferCount": None,
                    "rdpSocketCount": None,
                    "cleanupAllowed": False,
                }
            age = max(0.0, time.monotonic() - float(report["receivedAt"]))
            trusted = age <= ACTIVITY_REPORT_TTL_SECONDS
            active_count = int(report["activeTransferCount"])
            return {
                "leaseId": lease_id,
                "trusted": trusted,
                "activeTransferCount": active_count,
                "rdpSocketCount": int(report["rdpSocketCount"]),
                "sequence": int(report["sequence"]),
                "ageSeconds": int(age),
                "cleanupAllowed": trusted and active_count == 0,
            }

    def _claim_lease(self, lease_id: str) -> tuple[str, Path]:
        self._assert_transfer_root()
        for lease_path in self._lease_pool:
            if lease_path.is_symlink() or not lease_path.is_dir():
                raise CompanionError(500, "LEASE_DIRECTORY_NOT_REAL")
            marker = lease_path / LEASE_MARKER
            try:
                descriptor = os.open(
                    marker,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                try:
                    os.write(descriptor, lease_id.encode("ascii"))
                finally:
                    os.close(descriptor)
                return lease_path.name, lease_path
            except FileExistsError:
                continue
            except OSError as error:
                raise CompanionError(500, "LEASE_CLAIM_FAILED") from error
        raise CompanionError(409, "LEASE_POOL_EXHAUSTED")

    def cleanup_lease(self, lease_id: str, active: Any = _UNSET) -> dict[str, Any]:
        if active is not _UNSET:
            raise CompanionError(400, "LEASE_ACTIVITY_OPERATOR_FIELD_FORBIDDEN")
        lease_id = _required_lease_id(lease_id)
        with self._lock:
            self._assert_transfer_root()
            lease_path = self._leases.get(lease_id)
            if lease_path is None:
                raise CompanionError(404, "LEASE_NOT_FOUND")
            report = self._activity.get(lease_id)
            if report is None:
                raise CompanionError(409, "LEASE_ACTIVITY_UNAVAILABLE")
            age = time.monotonic() - float(report["receivedAt"])
            if age > ACTIVITY_REPORT_TTL_SECONDS:
                raise CompanionError(409, "LEASE_ACTIVITY_STALE")
            active_count = int(report["activeTransferCount"])
            if active_count != 0:
                raise CompanionError(409, "LEASE_TRANSFER_ACTIVE_OR_UNKNOWN")
            rdp_count = int(report["rdpSocketCount"])
            self._assert_lease_path(lease_path)
            try:
                for child in list(lease_path.iterdir()):
                    self._remove_lease_entry(child, lease_path)
            except OSError as error:
                raise CompanionError(409, "LEASE_CLEANUP_FAILED") from error
            self._leases.pop(lease_id, None)
            self._activity.pop(lease_id, None)
            return {
                "cleaned": True,
                "leaseId": lease_id,
                "directory": lease_path.name,
                "activeTransferCount": active_count,
                "rdpSocketCount": rdp_count,
            }

    def _assert_transfer_root(self) -> None:
        if self.transfer_root.is_symlink() or not self.transfer_root.is_dir():
            raise CompanionError(500, "TRANSFER_ROOT_INVALID")
        try:
            resolved = self.transfer_root.resolve(strict=True)
            current = os.stat(resolved, follow_symlinks=False)
        except OSError as error:
            raise CompanionError(500, "TRANSFER_ROOT_UNAVAILABLE") from error
        if resolved != self.transfer_root or (
            current.st_dev,
            current.st_ino,
        ) != self._transfer_identity:
            raise CompanionError(500, "TRANSFER_ROOT_REPLACED")
        if os.name != "nt" and (
            stat.S_IMODE(current.st_mode) != 0o555 or current.st_uid != 0
        ):
            raise CompanionError(500, "TRANSFER_ROOT_PARENT_WRITABLE")

    def _assert_lease_path(self, lease_path: Path) -> None:
        if lease_path.parent != self.transfer_root or lease_path.is_symlink() or not lease_path.is_dir():
            raise CompanionError(500, "LEASE_DIRECTORY_ESCAPE")
        real = lease_path.resolve(strict=True)
        if real != lease_path or real.parent != self.transfer_root:
            raise CompanionError(500, "LEASE_DIRECTORY_ESCAPE")

    def _remove_lease_entry(self, path: Path, lease_root: Path) -> None:
        if path.is_symlink():
            raise CompanionError(409, "LEASE_SYMLINK_PRESENT")
        if path.is_dir():
            real = path.resolve(strict=True)
            if real.parent != lease_root and not real.is_relative_to(lease_root):
                raise CompanionError(500, "LEASE_CONTENT_ESCAPE")
            for child in list(path.iterdir()):
                self._remove_lease_entry(child, lease_root)
            path.rmdir()
            return
        path.unlink()

    def record_audit(self, event: dict[str, Any]) -> None:
        allowed = {
            "event",
            "lease_id",
            "operator_id",
            "transfer_id",
            "direction",
            "extension",
            "filename_sha256",
            "bytes",
            "reason",
        }
        if set(event) != allowed:
            raise CompanionError(400, "AUDIT_FIELDS_INVALID")
        for field in ("event", "lease_id", "operator_id", "transfer_id", "reason"):
            _required_text(event[field], field)
        if event["event"] not in {"START", "COMPLETE", "FAIL", "CANCEL"}:
            raise CompanionError(400, "AUDIT_EVENT_INVALID")
        if event["direction"] not in {"UPLOAD", "DOWNLOAD"}:
            raise CompanionError(400, "AUDIT_DIRECTION_INVALID")
        if not isinstance(event["extension"], str) or any(
            character in CONTROL_CHARS for character in event["extension"]
        ):
            raise CompanionError(400, "AUDIT_EXTENSION_INVALID")
        if not isinstance(event["filename_sha256"], str) or not re.fullmatch(
            r"[0-9a-f]{64}", event["filename_sha256"]
        ):
            raise CompanionError(400, "AUDIT_FILENAME_DIGEST_INVALID")
        if not isinstance(event["bytes"], int) or event["bytes"] < 0:
            raise CompanionError(400, "AUDIT_BYTES_INVALID")
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        encoded = line.encode("utf-8")
        if len(encoded) > MAX_BODY_BYTES:
            raise CompanionError(413, "AUDIT_EVENT_TOO_LARGE")
        with self._lock:
            self._audit_file.write(line)
            self._audit_file.flush()
            os.fsync(self._audit_file.fileno())

    def record_control(
        self,
        action: str,
        operator_id: str,
        *,
        kill_switch_enabled: bool | None = None,
        lease_id: str | None = None,
    ) -> None:
        action = _required_text(action, "action")
        operator_id = _required_text(operator_id, "operator_id")
        if kill_switch_enabled is not None and not isinstance(kill_switch_enabled, bool):
            raise CompanionError(400, "CONTROL_KILL_SWITCH_ENABLED_INVALID")
        if lease_id is not None:
            lease_id = _required_text(lease_id, "lease_id")
        event: dict[str, Any] = {
            "event": "CONTROL",
            "action": action,
            "operator_id": operator_id,
        }
        if kill_switch_enabled is not None:
            event["kill_switch_enabled"] = kill_switch_enabled
        if lease_id is not None:
            event["lease_id"] = lease_id
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        if len(line.encode("utf-8")) > MAX_BODY_BYTES:
            raise CompanionError(413, "CONTROL_EVENT_TOO_LARGE")
        with self._lock:
            self._audit_file.write(line)
            self._audit_file.flush()
            os.fsync(self._audit_file.fileno())


def _read_json_body(handler: http.server.BaseHTTPRequestHandler) -> dict[str, Any]:
    header = handler.headers.get("Content-Length")
    try:
        size = int(header) if header is not None else MAX_BODY_BYTES + 1
    except ValueError as error:
        raise CompanionError(400, "CONTENT_LENGTH_INVALID") from error
    if size < 0 or size > MAX_BODY_BYTES:
        raise CompanionError(413, "REQUEST_TOO_LARGE")
    body = handler.rfile.read(size)
    if len(body) != size:
        raise CompanionError(400, "REQUEST_BODY_INCOMPLETE")
    try:
        decoded = body.decode("utf-8")
        value = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CompanionError(400, "REQUEST_JSON_INVALID") from error
    if not isinstance(value, dict):
        raise CompanionError(400, "REQUEST_JSON_OBJECT_REQUIRED")
    return value


def _authorization(handler: http.server.BaseHTTPRequestHandler, state: CompanionState) -> None:
    header = handler.headers.get("Authorization", "")
    prefix = "Bearer "
    if not header.startswith(prefix) or not hmac.compare_digest(
        header[len(prefix) :], state.redeem_secret
    ):
        raise CompanionError(401, "AUTHORIZATION_REQUIRED")


def _activity_authorization(
    handler: http.server.BaseHTTPRequestHandler, state: CompanionState
) -> None:
    header = handler.headers.get("Authorization", "")
    prefix = "Bearer "
    if not header.startswith(prefix) or not hmac.compare_digest(
        header[len(prefix) :], state.activity_secret
    ):
        raise CompanionError(401, "ACTIVITY_AUTHORIZATION_REQUIRED")


class CompanionHandler(http.server.BaseHTTPRequestHandler):
    """Small HTTP surface; the server socket is always wrapped in TLS."""

    server: CompanionHTTPServer

    def log_message(self, _format: str, *_args: Any) -> None:
        # Never log query values, cookies, Authorization, ticket or session.
        return

    def _send_json(
        self, status: int, payload: dict[str, Any], cookies: list[str] | None = None
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_BODY_BYTES:
            status, body = 500, b'{"error":"RESPONSE_TOO_LARGE"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, error: CompanionError) -> None:
        self._send_json(error.status, {"error": error.code})

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/healthz":
                self._send_json(200, {"status": "ok", "poc": True})
            elif path == "/v1/browser/handoff":
                ticket, session = self.server.state.issue_handoff()
                cookies = [
                    f"{COOKIE_TICKET}={ticket}; Path=/; Max-Age={GRANT_TTL_SECONDS}; "
                    "HttpOnly; Secure; SameSite=Strict",
                    f"{COOKIE_SESSION}={session}; Path=/; Max-Age={GRANT_TTL_SECONDS}; "
                    "HttpOnly; Secure; SameSite=Strict",
                ]
                self._send_json(200, {"location": "/v1/browser/handoff"}, cookies)
            elif path == "/v1/status":
                _authorization(self, self.server.state)
                self._send_json(
                    200,
                    {
                        "killSwitchEnabled": self.server.state.kill_switch_enabled,
                        "transferEnabled": self.server.state.transfer_enabled,
                        "policy": self.server.state.policy,
                    },
                )
            elif path == "/v1/policy":
                _authorization(self, self.server.state)
                self._send_json(
                    200,
                    {
                        "policy": self.server.state.policy,
                        "killSwitchEnabled": self.server.state.kill_switch_enabled,
                        "transferEnabled": self.server.state.transfer_enabled,
                    },
                )
            elif path == "/v1/lease/status":
                _authorization(self, self.server.state)
                query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                lease_ids = query.get("leaseId", [])
                if len(lease_ids) != 1:
                    raise CompanionError(400, "LEASE_ID_REQUIRED")
                self._send_json(200, self.server.state.activity_status(lease_ids[0]))
            else:
                self._send_json(404, {"error": "NOT_FOUND"})
        except CompanionError as error:
            self._error(error)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path in {
                "/v1/extension/redeem",
                "/v1/policy",
                "/v1/audit",
                "/v1/kill-switch",
                "/v1/lease/cleanup",
            }:
                _authorization(self, self.server.state)
            elif path == "/v1/activity":
                _activity_authorization(self, self.server.state)
            payload = _read_json_body(self)
            if path == "/v1/extension/redeem":
                result = self.server.state.redeem(
                    payload.get("ticket"), payload.get("browserSession")
                )
                self._send_json(200, result)
            elif path == "/v1/policy":
                policy = _required_text(payload.get("policy"), "policy")
                value = self.server.state.set_policy(policy)
                self.server.state.record_control(
                    "POLICY_CHANGE", payload.get("operatorId", "poc-operator")
                )
                self._send_json(200, {"policy": value})
            elif path == "/v1/audit":
                self.server.state.record_audit(payload)
                self._send_json(202, {"accepted": True})
            elif path == "/v1/kill-switch":
                if set(payload) != {"killSwitchEnabled"}:
                    raise CompanionError(400, "KILL_SWITCH_FIELDS_INVALID")
                kill_switch_enabled = self.server.state.set_kill_switch_enabled(
                    payload.get("killSwitchEnabled")
                )
                self.server.state.record_control(
                    "KILL_SWITCH",
                    "poc-operator",
                    kill_switch_enabled=kill_switch_enabled,
                )
                self._send_json(200, {"killSwitchEnabled": kill_switch_enabled})
            elif path == "/v1/activity":
                result = self.server.state.record_activity(payload.get("reports"))
                self._send_json(200, result)
            elif path == "/v1/lease/cleanup":
                if "active" in payload:
                    raise CompanionError(400, "LEASE_ACTIVITY_OPERATOR_FIELD_FORBIDDEN")
                lease_id = payload.get("leaseId", payload.get("lease_id"))
                result = self.server.state.cleanup_lease(lease_id)
                self.server.state.record_control(
                    "LEASE_CLEANUP", payload.get("operatorId", "poc-operator"),
                    lease_id=result["leaseId"],
                )
                self._send_json(200, result)
            else:
                self._send_json(404, {"error": "NOT_FOUND"})
        except CompanionError as error:
            self._error(error)


class CompanionHTTPServer(http.server.ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], state: CompanionState) -> None:
        super().__init__(address, CompanionHandler)
        self.state = state


def _read_secret(path: Path) -> str:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise CompanionError(500, "REDEEM_SECRET_UNAVAILABLE") from error
    return _required_text(value, "redeem_secret")


def create_server_from_environment() -> CompanionHTTPServer:
    runtime_root = Path(os.environ["REMOTE_OPS_FE01204_POC_RUNTIME_ROOT"])
    transfer_root = Path(os.environ["REMOTE_OPS_FE01204_POC_TRANSFER_ROOT"])
    audit_path = Path(os.environ["REMOTE_OPS_FE01204_POC_AUDIT_PATH"])
    secret_path = Path(os.environ["POC_REDEEM_SECRET_FILE"])
    activity_secret_path = Path(os.environ["POC_ACTIVITY_SECRET_FILE"])
    state = CompanionState(
        runtime_root=runtime_root,
        transfer_root=transfer_root,
        audit_path=audit_path,
        redeem_secret=_read_secret(secret_path),
        activity_secret=_read_secret(activity_secret_path),
        guacd_uid=int(os.environ.get("POC_GUACD_UID", "1000")),
        guacd_gid=int(os.environ.get("POC_GUACD_GID", "1000")),
        policy=os.environ.get("POC_POLICY", "BOTH"),
    )
    host = os.environ.get("POC_BIND_HOST", "127.0.0.1")
    port = int(os.environ.get("POC_BIND_PORT", "8443"))
    server = CompanionHTTPServer((host, port), state)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(
        os.environ["POC_TLS_CERT"],
        os.environ["POC_TLS_KEY"],
    )
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    server = create_server_from_environment()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.state.close()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
