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
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

MAX_BODY_BYTES = 64 * 1024
GRANT_TTL_SECONDS = 60
POLICIES = frozenset({"NO_FILE", "UPLOAD_ONLY", "DOWNLOAD_ONLY", "BOTH"})
COOKIE_TICKET = "remote_ops_guacamole_ticket"
COOKIE_SESSION = "remote_ops_browser_session"
LEASE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
CONTROL_CHARS = frozenset(chr(value) for value in range(32)) | {chr(127)}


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


def _opaque_lease_name() -> str:
    for _ in range(8):
        value = secrets.token_urlsafe(24).replace("-", "_").replace("~", "_")
        if LEASE_PATTERN.fullmatch(value):
            return value
    raise CompanionError(500, "LEASE_NAME_ALLOCATION_FAILED")


class CompanionState:
    """Thread-safe state for synthetic grants, policy and audit output."""

    def __init__(
        self,
        *,
        runtime_root: Path,
        transfer_root: Path,
        audit_path: Path,
        redeem_secret: str,
        guacd_uid: int = 1000,
        guacd_gid: int = 1000,
        policy: str = "BOTH",
    ) -> None:
        self.runtime_root = _secure_real_path(runtime_root, "runtime_root", directory=True)
        self.transfer_root = _contained(self.runtime_root, transfer_root, "transfer_root")
        self.transfer_root = _secure_real_path(self.transfer_root, "transfer_root", directory=True)
        self.audit_path = _contained(self.runtime_root, audit_path, "audit_path")
        self.audit_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        if self.audit_path.is_symlink():
            raise CompanionError(500, "AUDIT_PATH_SYMLINK")
        self.redeem_secret = _required_text(redeem_secret, "redeem_secret")
        if not isinstance(guacd_uid, int) or guacd_uid < 0:
            raise CompanionError(500, "INVALID_GUACD_UID")
        if not isinstance(guacd_gid, int) or guacd_gid < 0:
            raise CompanionError(500, "INVALID_GUACD_GID")
        if policy not in POLICIES:
            raise CompanionError(500, "INVALID_POLICY")
        self.guacd_uid = guacd_uid
        self.guacd_gid = guacd_gid
        self._policy = policy
        self._enabled = True
        self._grants: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        self._audit_fd = os.open(str(self.audit_path), flags | nofollow, 0o660)
        self._audit_file = os.fdopen(self._audit_fd, "a", encoding="utf-8", newline="")

    def close(self) -> None:
        with self._lock:
            self._audit_file.close()

    @property
    def policy(self) -> str:
        with self._lock:
            return self._policy

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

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

    def set_enabled(self, enabled: bool) -> bool:
        if not isinstance(enabled, bool):
            raise CompanionError(400, "INVALID_ENABLED")
        with self._lock:
            self._enabled = enabled
            return self._enabled

    def redeem(self, ticket: str, browser_session: str) -> dict[str, Any]:
        ticket = _required_text(ticket, "ticket")
        browser_session = _required_text(browser_session, "browser_session")
        with self._lock:
            if not self._enabled:
                raise CompanionError(409, "GLOBAL_TRANSFER_DISABLED")
            grant = self._grants.get(ticket)
            if grant is None or not hmac.compare_digest(grant["session"], browser_session):
                raise CompanionError(401, "REDEEM_GRANT_INVALID")
            if grant["redeemed"] or time.monotonic() - grant["created"] > GRANT_TTL_SECONDS:
                raise CompanionError(409, "REDEEM_GRANT_USED_OR_EXPIRED")
            lease_name = _opaque_lease_name()
            lease_path = self.transfer_root / lease_name
            try:
                lease_path.mkdir(mode=0o700)
                if hasattr(os, "chown"):
                    os.chown(lease_path, self.guacd_uid, self.guacd_gid)
            except FileExistsError as error:
                raise CompanionError(500, "LEASE_DIRECTORY_COLLISION") from error
            except OSError as error:
                raise CompanionError(500, "LEASE_DIRECTORY_CREATE_FAILED") from error
            grant["redeemed"] = True
            upload = self._policy in {"UPLOAD_ONLY", "BOTH"}
            download = self._policy in {"DOWNLOAD_ONLY", "BOTH"}
            return {
                "connectionId": "poc-connection",
                "leaseId": "poc-lease-" + hashlib.sha256(ticket.encode()).hexdigest()[:16],
                "launchReference": "poc-launch-" + secrets.token_hex(8),
                "operation": "INITIAL_REDEEM",
                "expiresAt": "2030-01-01T00:00:00Z",
                "uploadEnabled": upload,
                "downloadEnabled": download,
                "driveName": "RemoteOps 文件中转",
                "drivePath": "/transfer/" + lease_name,
                "createDrivePath": True,
            }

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
            elif path == "/v1/policy":
                self._send_json(
                    200,
                    {"policy": self.server.state.policy, "enabled": self.server.state.enabled},
                )
            else:
                self._send_json(404, {"error": "NOT_FOUND"})
        except CompanionError as error:
            self._error(error)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path in {"/v1/extension/redeem", "/v1/policy", "/v1/audit", "/v1/kill-switch"}:
                _authorization(self, self.server.state)
            payload = _read_json_body(self)
            if path == "/v1/extension/redeem":
                result = self.server.state.redeem(
                    payload.get("ticket"), payload.get("browserSession")
                )
                self._send_json(200, result)
            elif path == "/v1/policy":
                policy = _required_text(payload.get("policy"), "policy")
                self._send_json(200, {"policy": self.server.state.set_policy(policy)})
            elif path == "/v1/audit":
                self.server.state.record_audit(payload)
                self._send_json(202, {"accepted": True})
            elif path == "/v1/kill-switch":
                self._send_json(
                    200, {"enabled": self.server.state.set_enabled(payload.get("enabled"))}
                )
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
    state = CompanionState(
        runtime_root=runtime_root,
        transfer_root=transfer_root,
        audit_path=audit_path,
        redeem_secret=_read_secret(secret_path),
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
