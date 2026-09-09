from __future__ import annotations

import os
import shutil
import ssl
import subprocess
import threading
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Final

import pytest

TOKEN: Final = "synthetic-pve-token"
MARKER: Final = "REMOTE_OPS_PVE_RUNTIME_READY_V1"


class _PveTlsStub:
    def __init__(self, certificate: Path, private_key: Path) -> None:
        self.mode = "success"
        self._requests: list[tuple[str, str | None]] = []

        def handler_factory(
            stub: _PveTlsStub,
        ) -> type[BaseHTTPRequestHandler]:
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
                    stub._requests.append((self.path, self.headers.get("Authorization")))
                    if stub.mode == "timeout":
                        time.sleep(0.25)
                    if stub.mode == "unauthorized":
                        self.send_response(401)
                        self.end_headers()
                        return
                    if stub.mode == "offline":
                        # A TLS-reachable outage response exercises the stable
                        # provider-unavailable mapping without real egress.
                        self.send_response(503)
                        self.end_headers()
                        return
                    payload = (
                        b'{"data":{"name":"synthetic-vm","status":"running",'
                        b'"uptime":120,"cpu":0.1,"mem":1024,"maxmem":2048}}'
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    with suppress(OSError):
                        self.wfile.write(payload)

                def log_message(self, _format: str, *_args: object) -> None:
                    return

            return Handler

        self._server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler_factory(self),
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, private_key)
        self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self._server.server_port

    @property
    def endpoint(self) -> str:
        return f"https://127.0.0.1:{self.port}/api2/json"

    @property
    def requests(self) -> list[tuple[str, str | None]]:
        return self._requests

    def __enter__(self) -> _PveTlsStub:
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def _openssl() -> str:
    executable = shutil.which("openssl")
    if executable is None:
        pytest.skip("openssl is required for the controlled TLS stub")
    return executable


def _generate_certificate(directory: Path, name: str, common_name: str) -> tuple[Path, Path]:
    config = directory / f"{name}.cnf"
    config.write_text(
        """[req]
distinguished_name = req_distinguished_name
x509_extensions = v3_req
prompt = no

[req_distinguished_name]
CN = 127.0.0.1

[v3_req]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,digitalSignature,keyEncipherment
subjectAltName = IP:127.0.0.1
""",
        encoding="ascii",
        newline="\n",
    )
    # The CN is deliberately supplied through a separate config copy so the
    # wrong-CA case remains an independent certificate and trust root.
    if common_name != "127.0.0.1":
        config.write_text(
            config.read_text(encoding="ascii").replace("CN = 127.0.0.1", f"CN = {common_name}"),
            encoding="ascii",
            newline="\n",
        )
    certificate = directory / f"{name}.crt"
    private_key = directory / f"{name}.key"
    subprocess.run(
        [
            _openssl(),
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-sha256",
            "-days",
            "1",
            "-keyout",
            str(private_key),
            "-out",
            str(certificate),
            "-config",
            str(config),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return certificate, private_key


def _bash() -> str:
    if os.name == "nt":
        candidates = (
            Path(os.environ.get("PROGRAMFILES", "")) / "Git" / "bin" / "bash.exe",
            Path(os.environ.get("PROGRAMW6432", "")) / "Git" / "bin" / "bash.exe",
        )
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        pytest.skip("Git Bash is required for the controlled app-entrypoint probe")
    executable = shutil.which("bash")
    if executable is None:
        pytest.skip("bash is required for the controlled app-entrypoint probe")
    return executable


def _msys_path(path: Path) -> str:
    return path.as_posix()


def _run_entrypoint(
    *,
    entrypoint: Path,
    runtime_loader: Path,
    secrets: Path,
    runtime_state: Path,
    endpoint: str,
    ca_file: Path,
    timeout_seconds: str = "0.2",
) -> subprocess.CompletedProcess[str]:
    shutil.rmtree(runtime_state, ignore_errors=True)
    source = entrypoint.read_text(encoding="utf-8")
    probe_entrypoint = runtime_state.parent / "app-entrypoint-probe.sh"
    probe_entrypoint.write_text(
        source.replace("/usr/local/bin/remote-ops-runtime-env", _msys_path(runtime_loader))
        .replace("/run/secrets", _msys_path(secrets))
        .replace("/run/remote-ops", _msys_path(runtime_state)),
        encoding="utf-8",
        newline="\n",
    )
    probe_entrypoint.chmod(0o700)
    code = """
from app.core.config import Settings
from app.proxmox.provider import HttpProxmoxProvider, ProxmoxProviderError

settings = Settings()
try:
    snapshot = HttpProxmoxProvider(settings).get_vm_status(
        node="redacted-node", vm_id=100
    )
except ProxmoxProviderError as error:
    print("failure=" + error.reason.value)
else:
    print("success=" + snapshot.status.value)
"""
    environment = os.environ.copy()
    environment.update(
        {
            "APP_ENVIRONMENT": "controlled",
            "APP_BROWSER_TRANSPORT_MODE": "https",
            "APP_AUTH_COOKIE_SECURE": "true",
            "APP_DATABASE_URL": "sqlite:///entrypoint-probe",
            "APP_CORS_ORIGINS": '["https://example.invalid"]',
            "APP_PROXMOX_API_BASE_URL": endpoint,
            "APP_PROXMOX_CA_CERT_FILE": _msys_path(ca_file),
            "APP_PROXMOX_TIMEOUT_SECONDS": timeout_seconds,
            "APP_PROXMOX_REFRESH_BUDGET_SECONDS": "1",
            "APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS": "900",
            "PYTHONPATH": _msys_path(Path(__file__).resolve().parents[1]),
        }
    )
    return subprocess.run(
        [_bash(), _msys_path(probe_entrypoint), "python", "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )


def test_actual_entrypoint_settings_provider_tls_stub_fail_closed(tmp_path: Path) -> None:
    certificate, tls_key_path = _generate_certificate(tmp_path, "server", "127.0.0.1")
    wrong_ca, _wrong_key = _generate_certificate(tmp_path, "wrong-ca", "wrong-ca")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "proxmox_api_token").write_text(TOKEN + "\n", encoding="ascii", newline="\n")
    runtime_loader = tmp_path / "runtime-env.sh"
    runtime_loader.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
read_secret() { test -r "$1"; tr -d '\\r\\n' < "$1"; }
load_database_and_feishu_runtime_env() { :; }
""",
        encoding="ascii",
        newline="\n",
    )
    runtime_loader.chmod(0o700)
    entrypoint = Path(__file__).resolve().parents[2] / "deploy/p2-003/scripts/app-entrypoint.sh"

    with _PveTlsStub(certificate, tls_key_path) as stub:
        cases = (
            ("success", stub.endpoint, certificate, "0.2", "success=RUNNING"),
            ("wrong-ca", stub.endpoint, wrong_ca, "0.2", "failure=tls_error"),
            ("unauthorized", stub.endpoint, certificate, "0.2", "failure=unauthorized"),
            ("timeout", stub.endpoint, certificate, "0.05", "failure=timeout"),
            ("offline", stub.endpoint, certificate, "0.2", "failure=provider_unavailable"),
        )
        for mode, endpoint, ca_file, timeout_seconds, expected in cases:
            stub.mode = "success" if mode == "wrong-ca" else mode
            result = _run_entrypoint(
                entrypoint=entrypoint,
                runtime_loader=runtime_loader,
                secrets=secrets,
                runtime_state=tmp_path / f"runtime-state-{mode}",
                endpoint=endpoint,
                ca_file=ca_file,
                timeout_seconds=timeout_seconds,
            )
            output = (result.stdout or "") + (result.stderr or "")
            assert result.returncode == 0, output
            assert output.strip() == expected
            assert TOKEN not in output
            marker = tmp_path / f"runtime-state-{mode}" / "proxmox-runtime.present"
            assert marker.read_text(encoding="ascii").strip() == MARKER

        assert any(
            path == "/api2/json/nodes/redacted-node/qemu/100/status/current"
            and authorization == f"PVEAPIToken={TOKEN}"
            for path, authorization in stub.requests
        )
