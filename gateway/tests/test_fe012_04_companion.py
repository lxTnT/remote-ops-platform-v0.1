from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import threading
from http.cookies import SimpleCookie
from io import BytesIO
from pathlib import Path

import pytest

from app.poc.companion import (
    MAX_BODY_BYTES,
    CompanionError,
    CompanionHTTPServer,
    CompanionState,
    _read_json_body,
)


def make_state(tmp_path: Path) -> CompanionState:
    runtime = tmp_path / "runtime"
    transfer = runtime / "transfer"
    (runtime / "audit").mkdir(parents=True)
    transfer.mkdir(parents=True)
    leases = []
    for index in range(8):
        lease = transfer / f"{index:032x}"
        lease.mkdir()
        lease.chmod(0o700)
        leases.append(lease)
    transfer.chmod(0o555)
    lease_stat = leases[0].stat()
    return CompanionState(
        runtime_root=runtime,
        transfer_root=transfer,
        audit_path=runtime / "audit" / "audit.jsonl",
        redeem_secret="fixture-secret",
        guacd_uid=lease_stat.st_uid,
        guacd_gid=lease_stat.st_gid,
    )


def redeem_fixture(state: CompanionState) -> dict[str, object]:
    ticket, session = state.issue_handoff()
    return state.redeem(ticket, session)


def test_handoff_is_one_time_and_policy_is_dynamic(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    try:
        ticket, session = state.issue_handoff()
        result = state.redeem(ticket, session)
        assert result["connectionId"] == "poc-connection"
        assert result["drivePath"].startswith("/transfer/")
        assert result["uploadEnabled"] is True
        assert result["downloadEnabled"] is True
        with pytest.raises(CompanionError, match="REDEEM_GRANT_USED_OR_EXPIRED"):
            state.redeem(ticket, session)

        expected = {
            "NO_FILE": (False, False),
            "UPLOAD_ONLY": (True, False),
            "DOWNLOAD_ONLY": (False, True),
            "BOTH": (True, True),
        }
        for policy, enabled in expected.items():
            state.set_policy(policy)
            result = redeem_fixture(state)
            assert (result["uploadEnabled"], result["downloadEnabled"]) == enabled
    finally:
        state.close()


def test_kill_switch_is_fail_closed_without_touching_existing_runtime(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    try:
        state.set_enabled(False)
        ticket, session = state.issue_handoff()
        with pytest.raises(CompanionError, match="GLOBAL_TRANSFER_DISABLED"):
            state.redeem(ticket, session)
        assert len(list((tmp_path / "runtime" / "transfer").iterdir())) == 8
    finally:
        state.close()


def test_audit_is_structured_and_rejects_injection_or_oversize(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    try:
        event = {
            "event": "START",
            "lease_id": "lease-redacted",
            "operator_id": "operator-redacted",
            "transfer_id": "transfer-redacted",
            "direction": "UPLOAD",
            "extension": "txt",
            "filename_sha256": hashlib.sha256(b"fixture.txt").hexdigest(),
            "bytes": 0,
            "reason": "TRANSFER_STARTED",
        }
        state.record_audit(event)
        line = (tmp_path / "runtime" / "audit" / "audit.jsonl").read_text(encoding="utf-8")
        assert json.loads(line) == event
        injected = dict(event, reason="bad\nfield")
        with pytest.raises(CompanionError, match="INVALID_REASON"):
            state.record_audit(injected)
        oversized = dict(event, reason="x" * MAX_BODY_BYTES)
        with pytest.raises(CompanionError, match="AUDIT_EVENT_TOO_LARGE"):
            state.record_audit(oversized)
    finally:
        state.close()


def test_json_request_body_has_a_hard_64k_limit() -> None:
    class FakeHandler:
        def __init__(self, body: bytes, declared_size: int) -> None:
            self.headers = {"Content-Length": str(declared_size)}
            self.rfile = BytesIO(body)

    body = b"{" + b"x" * MAX_BODY_BYTES + b"}"
    with pytest.raises(CompanionError, match="REQUEST_TOO_LARGE"):
        _read_json_body(FakeHandler(body, len(body)))


def test_http_handoff_redeem_and_kill_switch_use_cookie_and_secret_seams(
    tmp_path: Path,
) -> None:
    state = make_state(tmp_path)
    server = CompanionHTTPServer(("127.0.0.1", 0), state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def send(
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        connection = http.client.HTTPConnection(*server.server_address, timeout=2)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.getheaders(), response.read()
        finally:
            connection.close()

    try:
        status, cookies, response_body = send("GET", "/v1/browser/handoff")
        assert status == 200
        assert json.loads(response_body) == {"location": "/v1/browser/handoff"}
        cookie_headers = [value for name, value in cookies if name.lower() == "set-cookie"]
        assert len(cookie_headers) == 2
        assert all(
            "HttpOnly" in value and "Secure" in value and "SameSite=Strict" in value
            for value in cookie_headers
        )
        parsed = SimpleCookie()
        for value in cookie_headers:
            parsed.load(value)
        ticket = parsed["remote_ops_guacamole_ticket"].value
        session = parsed["remote_ops_browser_session"].value

        body = json.dumps({"ticket": ticket, "browserSession": session}).encode("utf-8")
        status, _headers, response_body = send(
            "POST",
            "/v1/extension/redeem",
            body=body,
            headers={
                "Authorization": "Bearer fixture-secret",
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            },
        )
        assert status == 200
        redeemed = json.loads(response_body)
        assert redeemed["connectionId"] == "poc-connection"
        assert redeemed["drivePath"].startswith("/transfer/")

        status, _headers, _response_body = send("POST", "/v1/kill-switch", body=b"{}")
        assert status == 401

        body = json.dumps({"enabled": False}).encode("utf-8")
        status, _headers, response_body = send(
            "POST",
            "/v1/kill-switch",
            body=body,
            headers={
                "Authorization": "Bearer fixture-secret",
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            },
        )
        assert status == 200
        assert json.loads(response_body) == {"enabled": False}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        state.close()


def test_runtime_symlink_escape_is_rejected(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    transfer = runtime / "transfer"
    outside = tmp_path / "outside"
    transfer.mkdir(parents=True)
    lease = transfer / "0123456789abcdef0123456789abcdef"
    lease.mkdir()
    transfer.chmod(0o555)
    lease.chmod(0o700)
    outside.mkdir()
    link = runtime / "audit"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(CompanionError, match="AUDIT_PATH_PARENT_SYMLINK"):
        CompanionState(
            runtime_root=runtime,
            transfer_root=transfer,
            audit_path=link / "audit.jsonl",
            redeem_secret="fixture-secret",
            guacd_uid=lease.stat().st_uid,
            guacd_gid=lease.stat().st_gid,
        )


def test_compose_companion_audit_bind_targets_the_audit_file() -> None:
    compose = Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc/docker-compose.yml"
    text = compose.read_text(encoding="utf-8")
    companion = re.search(r"(?ms)^  companion:\n(.*?)(?=^  guacamole:)", text)
    assert companion is not None
    assert re.search(
        r"source: \$\{FE012_04_POC_AUDIT_HOST_PATH[^\n]*\n"
        r"\s+target: /poc-runtime/audit/audit\.jsonl",
        companion.group(1),
    )


def test_lease_pool_rejects_a_symlink_placeholder(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    transfer = runtime / "transfer"
    audit = runtime / "audit"
    transfer.mkdir(parents=True)
    audit.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (transfer / ".keep").symlink_to(outside / "keep")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(CompanionError, match="LEASE_DIRECTORY_NOT_REAL"):
        CompanionState(
            runtime_root=runtime,
            transfer_root=transfer,
            audit_path=audit / "audit.jsonl",
            redeem_secret="fixture-secret",
            guacd_uid=os.getuid() if hasattr(os, "getuid") else 0,
            guacd_gid=os.getgid() if hasattr(os, "getgid") else 0,
        )


def test_companion_rejects_transfer_root_replacement(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    transfer = tmp_path / "runtime" / "transfer"
    old_transfer = tmp_path / "runtime" / "transfer-old"
    try:
        transfer.rename(old_transfer)
        transfer.mkdir()
        transfer.chmod(0o555)
        with pytest.raises(CompanionError, match="TRANSFER_ROOT_REPLACED"):
            redeem_fixture(state)
    finally:
        state.close()
