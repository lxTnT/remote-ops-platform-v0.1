from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import subprocess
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
        lease.chmod(0o750)
        leases.append(lease)
    transfer.chmod(0o555)
    lease_stat = leases[0].stat()
    guacd_uid = lease_stat.st_uid if lease_stat.st_uid > 0 else 1000
    guacd_gid = lease_stat.st_gid if lease_stat.st_gid > 0 else 1000
    if os.name != "nt" and (lease_stat.st_uid == 0 or lease_stat.st_gid == 0):
        for lease in leases:
            os.chown(lease, guacd_uid, guacd_gid)
    return CompanionState(
        runtime_root=runtime,
        transfer_root=transfer,
        audit_path=runtime / "audit" / "audit.jsonl",
        redeem_secret="fixture-secret",
        activity_secret="fixture-activity-secret",
        guacd_uid=guacd_uid,
        guacd_gid=guacd_gid,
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


def test_companion_rejects_root_guacd_identity(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    transfer = runtime / "transfer"
    audit = runtime / "audit"
    transfer.mkdir(parents=True)
    audit.mkdir()
    transfer.chmod(0o555)
    with pytest.raises(CompanionError, match="INVALID_GUACD_UID"):
        CompanionState(
            runtime_root=runtime,
            transfer_root=transfer,
            audit_path=audit / "audit.jsonl",
            redeem_secret="fixture-secret",
            activity_secret="fixture-activity-secret",
            guacd_uid=0,
            guacd_gid=1000,
        )
    with pytest.raises(CompanionError, match="INVALID_GUACD_GID"):
        CompanionState(
            runtime_root=runtime,
            transfer_root=transfer,
            audit_path=audit / "audit.jsonl",
            redeem_secret="fixture-secret",
            activity_secret="fixture-activity-secret",
            guacd_uid=1000,
            guacd_gid=0,
        )
    with pytest.raises(CompanionError, match="INVALID_GUACD_UID"):
        CompanionState(
            runtime_root=runtime,
            transfer_root=transfer,
            audit_path=audit / "audit.jsonl",
            redeem_secret="fixture-secret",
            activity_secret="fixture-activity-secret",
            guacd_uid=2147483648,
            guacd_gid=1000,
        )


def test_kill_switch_is_fail_closed_without_touching_existing_runtime(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    try:
        state.set_kill_switch_enabled(True)
        assert state.kill_switch_enabled is True
        assert state.transfer_enabled is False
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

        # The old ambiguous field is a stable contract error.  The endpoint
        # accepts exactly one explicit kill-switch field.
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
        assert status == 400
        assert json.loads(response_body) == {"error": "KILL_SWITCH_FIELDS_INVALID"}

        body = json.dumps({"killSwitchEnabled": True}).encode("utf-8")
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
        assert json.loads(response_body) == {"killSwitchEnabled": True}

        status, _headers, response_body = send(
            "GET",
            "/v1/status",
            headers={"Authorization": "Bearer fixture-secret"},
        )
        assert status == 200
        assert json.loads(response_body)["killSwitchEnabled"] is True
        assert json.loads(response_body)["transferEnabled"] is False

        body = json.dumps({"killSwitchEnabled": False}).encode("utf-8")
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
        assert json.loads(response_body) == {"killSwitchEnabled": False}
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
    lease.chmod(0o750)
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
            activity_secret="fixture-activity-secret",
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
            activity_secret="fixture-activity-secret",
            guacd_uid=max(os.getuid(), 1) if hasattr(os, "getuid") else 1000,
            guacd_gid=max(os.getgid(), 1) if hasattr(os, "getgid") else 1000,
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


def test_cleanup_requires_fresh_extension_activity_and_preserves_rdp(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    transfer_root = tmp_path / "runtime" / "transfer"
    try:
        redeemed = redeem_fixture(state)
        lease_id = str(redeemed["leaseId"])
        with pytest.raises(CompanionError, match="LEASE_ACTIVITY_OPERATOR_FIELD_FORBIDDEN"):
            state.cleanup_lease(lease_id, False)
        with pytest.raises(CompanionError, match="LEASE_ACTIVITY_UNAVAILABLE"):
            state.cleanup_lease(lease_id)

        state.record_activity(
            [
                {
                    "leaseId": lease_id,
                    "activeTransferCount": 0,
                    "rdpSocketCount": 1,
                    "sequence": 1,
                }
            ]
        )
        status = state.activity_status(lease_id)
        assert status["trusted"] is True
        assert status["activeTransferCount"] == 0
        assert status["rdpSocketCount"] == 1
        assert status["cleanupAllowed"] is True

        result = state.cleanup_lease(lease_id)
        assert result["cleaned"] is True
        assert not any((transfer_root / result["directory"]).iterdir())
    finally:
        state.close()


def test_activity_endpoint_is_extension_only_and_cleanup_rejects_operator_active_false(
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
        redeemed = redeem_fixture(state)
        lease_id = str(redeemed["leaseId"])
        operator_cleanup = json.dumps(
            {"leaseId": lease_id, "active": False, "operatorId": "operator-redacted"}
        ).encode("utf-8")
        status, _headers, response = send(
            "POST",
            "/v1/lease/cleanup",
            body=operator_cleanup,
            headers={
                "Authorization": "Bearer fixture-secret",
                "Content-Type": "application/json",
                "Content-Length": str(len(operator_cleanup)),
            },
        )
        assert status == 400
        assert json.loads(response) == {"error": "LEASE_ACTIVITY_OPERATOR_FIELD_FORBIDDEN"}

        report = json.dumps(
            {
                "reports": [
                    {
                        "leaseId": lease_id,
                        "activeTransferCount": 0,
                        "rdpSocketCount": 1,
                        "sequence": 1,
                    }
                ]
            }
        ).encode("utf-8")
        status, _headers, response = send(
            "POST",
            "/v1/activity",
            body=report,
            headers={
                "Authorization": "Bearer fixture-activity-secret",
                "Content-Type": "application/json",
                "Content-Length": str(len(report)),
            },
        )
        assert status == 200
        assert json.loads(response) == {"accepted": True, "ignored": []}

        status, _headers, response = send(
            "GET",
            f"/v1/lease/status?leaseId={lease_id}",
            headers={"Authorization": "Bearer fixture-secret"},
        )
        assert status == 200
        assert json.loads(response)["cleanupAllowed"] is True

        cleanup = json.dumps(
            {"leaseId": lease_id, "operatorId": "operator-redacted"}
        ).encode("utf-8")
        status, _headers, response = send(
            "POST",
            "/v1/lease/cleanup",
            body=cleanup,
            headers={
                "Authorization": "Bearer fixture-secret",
                "Content-Type": "application/json",
                "Content-Length": str(len(cleanup)),
            },
        )
        assert status == 200
        assert json.loads(response)["cleaned"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        state.close()


def test_closed_lease_activity_is_ignored_and_next_lease_stays_trusted(
    tmp_path: Path,
) -> None:
    state = make_state(tmp_path)
    try:
        first = redeem_fixture(state)
        first_id = str(first["leaseId"])
        state.record_activity(
            [
                {
                    "leaseId": first_id,
                    "activeTransferCount": 0,
                    "rdpSocketCount": 0,
                    "sequence": 1,
                }
            ]
        )
        state.cleanup_lease(first_id)

        second = redeem_fixture(state)
        second_id = str(second["leaseId"])
        result = state.record_activity(
            [
                {
                    "leaseId": first_id,
                    "activeTransferCount": 0,
                    "rdpSocketCount": 0,
                    "sequence": 2,
                },
                {
                    "leaseId": second_id,
                    "activeTransferCount": 0,
                    "rdpSocketCount": 1,
                    "sequence": 1,
                },
            ]
        )
        assert result == {"accepted": True, "ignored": [first_id]}
        assert state.activity_status(second_id)["cleanupAllowed"] is True
    finally:
        state.close()


def test_compose_and_scripts_bind_guacd_and_both_tls_names() -> None:
    root = Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc"
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    prepare = (root / "scripts/prepare.sh").read_text(encoding="utf-8")
    cleanup = (root / "scripts/cleanup-leases.sh").read_text(encoding="utf-8")
    tomcat_tls = (root / "scripts/tomcat-tls-entrypoint.sh").read_text(encoding="utf-8")
    runbook = (root / "COMPANY-POC-RUNBOOK.md").read_text(encoding="utf-8")
    preflight = (root / "scripts/preflight.sh").read_text(encoding="utf-8")
    assert 'target: /opt/guacamole/entrypoint.d/600-fe01204-tls.sh' in compose
    assert 'target: /poc-runtime/ca/guacamole-key.pem' in compose
    assert 'group_add:' in compose and 'FE012_04_POC_GUACD_GID' in compose
    assert 'FE012_04_POC_GUACAMOLE_UID=1001' in (root / '.env.example').read_text(
        encoding='utf-8'
    )
    assert 'id -u' in prepare and 'must run as root' in prepare
    for script in (prepare, preflight):
        assert 'assert_non_root_identity "guacd"' in script
        assert 'assert_non_root_identity "Guacamole"' in script
    assert 'chmod 0400' in prepare and 'chown "${guacamole_uid}:${guacamole_gid}"' in prepare
    assert 'chmod 0440 "${shared_secret}"' in prepare
    assert 'chown "0:${guacd_gid}" "${shared_secret}"' in prepare
    assert 'guacamole-key.pem' in prepare and 'cmp -s' in prepare
    assert 'target: /run/poc-tls/companion-key.pem' in compose
    assert re.search(r'127\.0\.0\.1:\$\{FE012_04_POC_BIND_PORT:-8184\}:8443', compose)
    assert 'Http11AprProtocol' in tomcat_tls
    assert 'certificateFile' in tomcat_tls
    assert 'certificateKeyFile' in tomcat_tls
    assert '/poc-runtime/ca/companion-ca.pem' in tomcat_tls
    assert '/poc-runtime/ca/guacamole-key.pem' in tomcat_tls
    assert "parameter.guacd-host=guacd" in prepare
    assert "parameter.guacd-port=4822" in prepare
    assert "subjectAltName=DNS:companion,IP:127.0.0.1" in prepare
    assert '"active":false' not in cleanup
    assert "--cacert" in cleanup and "-k" not in cleanup
    assert "https://127.0.0.1:8443/v1/browser/handoff" in runbook
    assert "https://127.0.0.1:8184/guacamole" in runbook


def test_builder_and_validator_have_v055rc3_complete_archive_contract() -> None:
    root = Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc"
    builder = (root / "tools/build-poc-package.ps1").read_text(encoding="utf-8")
    validator = (root / "validator/fe012_04_validator.py").read_text(encoding="utf-8")
    assert "v0.5.5-rc3" in builder
    assert "--no-cache" in builder
    assert "rewrite-timestamp=true" in builder
    assert "SOURCE_DATE_EPOCH=315532800" in builder
    assert "src/main" in builder and "src/test" in builder
    assert "canonical" in builder.lower()
    assert "guacamole/guacamole:1.6.0" in builder
    assert "guacamole/guacd:1.6.0" in builder
    assert "mysql:8.0" in builder
    assert "docker image tag" in builder
    assert "$guacamoleExportTag, $guacdExportTag, $mysqlExportTag" in builder
    assert "Get-DockerArchiveConfigId" in builder
    powershell_validator = (root / "tools/validate-poc-package.ps1").read_text(
        encoding="utf-8"
    )
    assert "Assert-PendingCompanyContract" in powershell_validator
    assert "validate-pending-contract.ps1" in builder
    assert "assert-runtime-ingress.sh" in builder
    assert "validate_runtime_ingress.py" in builder
    assert "test_runtime_ingress.py" in builder
    assert "COMPANY-AI-EXECUTION-PROMPT.md" in builder
    assert "runtime image archive must contain exactly four image records" in powershell_validator
    assert "runtime image archive is missing a distinct tagged image record" in powershell_validator
    assert 'runtime_image_count_contract = "runtime-image-count=4"' in validator
    assert "value == repository" in validator
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    image_lines = [line for line in compose.splitlines() if line.strip().startswith("image:")]
    assert len(image_lines) == 4
    assert all("_IMAGE:?set" in line and "_IMAGE_DIGEST" not in line for line in image_lines)
    load_images = (root / "scripts/load-images.sh").read_text(encoding="utf-8")
    assert "verify_local_image.py" in load_images
    dockerfile = (root / "companion/Dockerfile").read_text(encoding="utf-8")
    assert "ARG SOURCE_DATE_EPOCH=315532800" in dockerfile


def test_operational_build_and_validation_files_reject_stale_rc_residue(
    tmp_path: Path,
) -> None:
    root = Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc"
    builder = (root / "tools/build-poc-package.ps1").read_text(encoding="utf-8")
    package_files_match = re.search(
        r"\$packageFiles\s*=\s*@\((.*?)\n\s*\)", builder, re.DOTALL
    )
    assert package_files_match, "builder must expose the canonical package file list"
    package_relatives = re.findall(r"'([^']+)'", package_files_match.group(1))
    assert package_relatives, "canonical package file list must not be empty"
    assert len(package_relatives) == len(set(package_relatives)), (
        "canonical package file list must not contain duplicates"
    )
    operational_files = tuple(root / relative for relative in package_relatives)
    assert all(path.is_file() for path in operational_files)
    stale_rc = re.compile(
        r"v0[.]5[.](?:0|1|2|3|4|5-rc1)(?![0-9])|"
        r"v0-5-(?:0|1|2|3|4|5-rc1)(?![0-9-])"
    )

    def assert_current_rc(path: Path) -> None:
        text = path.read_text(encoding="utf-8")
        assert not stale_rc.search(text), f"stale RC residue in {path.name}"

    for source in operational_files:
        assert_current_rc(source)
        for index, stale in enumerate(("v0.5.4", "v0.5.5-rc1")):
            candidate = tmp_path / f"{source.name}.{index}"
            candidate.write_text(
                source.read_text(encoding="utf-8") + f"\n# stale candidate {stale}\n",
                encoding="utf-8",
            )
            with pytest.raises(AssertionError):
                assert_current_rc(candidate)


def test_v055rc3_operator_ingress_and_runtime_ownership_gate_are_native() -> None:
    root = Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc"
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    deploy = (root / "scripts/deploy.sh").read_text(encoding="utf-8")
    validate = (root / "scripts/validate.sh").read_text(encoding="utf-8")
    runtime_gate = (root / "scripts/assert-runtime-ingress.sh").read_text(encoding="utf-8")
    assert "remote-ops-fe012-04-poc-v0-5-5-rc3-companion-ingress" in compose
    assert "remote-ops-fe012-04-poc-v0-5-5-rc3-guacamole-ingress" in compose
    assert 'com.docker.network.bridge.enable_ip_masquerade: "false"' in compose
    assert 'com.docker.network.bridge.enable_icc: "false"' in compose
    assert "--force-recreate mysql guacd companion guacamole" in deploy
    assert validate.index("assert-runtime-ingress.sh") < validate.index("smoke-rest-tree.sh")
    assert "compose ps -q companion" in runtime_gate
    assert "compose ps -q guacamole" in runtime_gate
    assert ".NetworkSettings.Ports" in runtime_gate


def test_v055rc3_compose_validator_rejects_ingress_isolation_regressions(tmp_path: Path) -> None:
    root = Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc"
    tool = root / "validator/fe012_04_validator.py"
    spec = importlib.util.spec_from_file_location("fe01204_ingress_validator", tool)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    compose_path = root / "docker-compose.yml"
    compose = compose_path.read_text(encoding="utf-8")
    module.validate_compose(compose_path)

    mutations = {
        "internal": compose.replace(
            "  fe012-04-poc-companion-ingress:\n"
            "    name: remote-ops-fe012-04-poc-v0-5-5-rc3-companion-ingress\n"
            "    driver: bridge\n",
            "  fe012-04-poc-companion-ingress:\n"
            "    name: remote-ops-fe012-04-poc-v0-5-5-rc3-companion-ingress\n"
            "    internal: true\n"
            "    driver: bridge\n",
        ),
        "masquerade": compose.replace(
            'com.docker.network.bridge.enable_ip_masquerade: "false"',
            'com.docker.network.bridge.enable_ip_masquerade: "true"',
        ),
        "missing-member": compose.replace(
            "      - fe012-04-poc-extension-control\n"
            "      - fe012-04-poc-companion-ingress\n\n  guacamole:",
            "      - fe012-04-poc-extension-control\n\n  guacamole:",
        ),
        "database-member": compose.replace(
            "    networks:\n      - fe012-04-poc-db\n    healthcheck:",
            "    networks:\n"
            "      - fe012-04-poc-db\n"
            "      - fe012-04-poc-companion-ingress\n"
            "    healthcheck:",
        ),
    }
    for name, mutated in mutations.items():
        assert mutated != compose, f"mutation did not alter Compose: {name}"
        candidate = tmp_path / f"{name}.yml"
        candidate.write_text(mutated, encoding="utf-8", newline="\n")
        with pytest.raises(module.ValidationError):
            module.validate_compose(candidate)


def test_powershell_pending_contract_rejects_pass_and_crlf(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if powershell is None:
        pytest.skip("PowerShell is unavailable")
    root = Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc"
    helper = root / "tools/validate-pending-contract.ps1"
    status = tmp_path / "POC-STATUS.txt"
    template = tmp_path / "POC-12-FIELDS.template.md"
    source_commit = "a" * 40
    status.write_bytes(
        (
            "POC ONLY / NON-DELIVERY / SOURCE-COMMIT="
            f"{source_commit} / COMPANY=PENDING\n"
        ).encode("utf-8")
    )
    fields = (
        "POC_PACKAGE_OR_SOURCE_MATCH",
        "DYNAMIC_LEASE_POLICY",
        "WINDOWS_VIRTUAL_DRIVE",
        "UPLOAD_EVENT_ACCURATE",
        "DOWNLOAD_EVENT_ACCURATE",
        "DIRECTION_BLOCKING",
        "CONCURRENCY_LIMIT",
        "GLOBAL_CANCEL",
        "AUDIT_FAIL_CLOSED",
        "LEASE_DIRECTORY_ISOLATION",
        "CLEANUP_WITHOUT_RDP_BREAK",
        "POC_RESULT",
    )
    pending = "".join(f"{field}=PENDING\n" for field in fields)
    template.write_bytes(pending.encode("utf-8"))
    command = (
        f". '{helper}'; "
        f"Assert-PendingCompanyContract -StatusPath '{status}' "
        f"-TemplatePath '{template}' -SourceCommit '{source_commit}'"
    )
    base = [
        powershell,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        command,
    ]
    assert subprocess.run(base, capture_output=True, text=True).returncode == 0

    status.write_bytes(
        (
            "POC ONLY / NON-DELIVERY / SOURCE-COMMIT="
            f"{source_commit} / COMPANY=PASS\n"
        ).encode("utf-8")
    )
    assert subprocess.run(base, capture_output=True, text=True).returncode != 0
    status.write_bytes(
        (
            "POC ONLY / NON-DELIVERY / SOURCE-COMMIT="
            f"{source_commit} / COMPANY=PENDING\n"
        ).encode("utf-8")
    )

    template.write_bytes(pending.replace("POC_RESULT=PENDING", "POC_RESULT=PASS").encode("utf-8"))
    assert subprocess.run(base, capture_output=True, text=True).returncode != 0

    template.write_bytes(pending.replace("\n", "\r\n").encode("utf-8"))
    assert subprocess.run(base, capture_output=True, text=True).returncode != 0


def test_python_pending_contract_rejects_duplicate_company_field(tmp_path: Path) -> None:
    tool = (
        Path(__file__).parents[2]
        / "deploy/p2-003/fe012-04-poc/validator/fe012_04_validator.py"
    )
    spec = importlib.util.spec_from_file_location("fe01204_validator_contract", tool)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    template = tmp_path / "template.md"
    lines = [f"{field}=PENDING" for field in module.COMPANY_FIELDS]
    lines.append("POC_RESULT=PENDING")
    template.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(module.ValidationError, match="exactly once"):
        module.validate_template(template)


def test_portable_docker_config_digest_accepts_both_archive_layouts() -> None:
    tool = (
        Path(__file__).parents[2]
        / "deploy/p2-003/fe012-04-poc/tools/verify_local_image.py"
    )
    spec = importlib.util.spec_from_file_location("fe01204_verify_image", tool)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    digest = "a" * 64
    assert module.config_digest(f"blobs/sha256/{digest}") == f"sha256:{digest}"
    assert module.config_digest(f"{digest}.json") == f"sha256:{digest}"


def test_compose_port_validator_accepts_expanded_loopback_bindings() -> None:
    tool = (
        Path(__file__).parents[2]
        / "deploy/p2-003/fe012-04-poc/tools/validate_compose_ports.py"
    )
    spec = importlib.util.spec_from_file_location("fe01204_validate_ports", tool)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rendered = {
        "services": {
            "companion": {
                "ports": [
                    {
                        "host_ip": "127.0.0.1",
                        "target": 8443,
                        "published": "8443",
                        "protocol": "tcp",
                    }
                ]
            },
            "guacamole": {
                "ports": [
                    {
                        "host_ip": "127.0.0.1",
                        "target": 8443,
                        "published": "8184",
                        "protocol": "tcp",
                    }
                ]
            },
        }
    }
    module.validate_bindings(rendered, guacamole_port=8184, companion_port=8443)

    rendered["services"]["guacamole"]["ports"][0]["host_ip"] = "0.0.0.0"
    with pytest.raises(ValueError, match="loopback"):
        module.validate_bindings(rendered, guacamole_port=8184, companion_port=8443)


def test_runtime_validator_initializes_the_isolated_runtime_root() -> None:
    validate = (
        Path(__file__).parents[2]
        / "deploy/p2-003/fe012-04-poc/scripts/validate.sh"
    ).read_text(encoding="utf-8")
    assert validate.index("assert_runtime_paths") < validate.index(
        'python3 "${ROOT_DIR}/validator/fe012_04_validator.py"'
    )


def test_docker_archive_canonicalizer_sorts_top_level_image_entries() -> None:
    tool = (
        Path(__file__).parents[2]
        / "deploy/p2-003/fe012-04-poc/tools/canonicalize_docker_archive.py"
    )
    spec = importlib.util.spec_from_file_location("fe01204_archive", tool)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    first = [
        {"Config": "blobs/sha256/b", "RepoTags": None, "Layers": ["layer-b"]},
        {"Config": "blobs/sha256/a", "RepoTags": None, "Layers": ["layer-a"]},
    ]
    second = list(reversed(first))
    canonical_first = module.canonical_payload(
        "manifest.json", json.dumps(first).encode("utf-8")
    )
    canonical_second = module.canonical_payload(
        "manifest.json", json.dumps(second).encode("utf-8")
    )
    assert canonical_first == canonical_second
    assert json.loads(canonical_first)[0]["Config"] == "blobs/sha256/a"


def test_rollback_remove_data_removes_opaque_lease_directories() -> None:
    rollback = (
        Path(__file__).parents[2] / "deploy/p2-003/fe012-04-poc/scripts/rollback.sh"
    ).read_text(encoding="utf-8")
    assert "rmdir -- \"${lease}\"" in rollback
    assert "lease directories removed" in rollback
