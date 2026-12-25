"""Opt-in verification of HTTPS rotation against a private Windows nginx copy.

Run only on an isolated Windows workstation with REMOTEOPS_TEST_NGINX_WINDOWS=1.
The supplied executable is the separately signature-verified nginx/Windows 1.28.3.
The fixture binds only the loopback address on a transient high port, has its own
prefix, pid and logs, and uses a disposable local CA without installing it.
"""

import hashlib
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError
from runtime_release.https_store import HttpsStore

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("REMOTEOPS_TEST_NGINX_WINDOWS") != "1",
    reason="explicit opt-in and the isolated Windows nginx fixture are required",
)
LOOPBACK = "127.0.0.1"
NGINX_SHA = "398aee6abe32386a8f710df93e2f08d8b5e2d23f656e0fab18c3f8bc1a9d9a06"


def _issue_pair(path):
    openssl = Path("C:/Program Files/Git/usr/bin/openssl.exe")
    assert openssl.is_file()

    def run(*args):
        subprocess.run(
            [openssl, *args], cwd=path, stdin=subprocess.DEVNULL, capture_output=True,
            check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
        )

    (path / "tls.cnf").write_text(
        "[req]\ndistinguished_name=names\n[names]\n"
        "[ca]\nbasicConstraints=critical,CA:true\nkeyUsage=critical,keyCertSign,cRLSign\n"
        "[leaf]\nbasicConstraints=critical,CA:false\nextendedKeyUsage=serverAuth\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\nsubjectAltName=IP:127.0.0.1\n",
        encoding="ascii",
    )
    for label in ("ca", "first", "next"):
        run("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-out", f"{label}.key")
        if label == "ca":
            run("req", "-new", "-x509", "-key", "ca.key", "-out", "ca.crt",
                "-subj", "/CN=Isolated Test CA", "-config", "tls.cnf",
                "-extensions", "ca", "-days", "2")
        else:
            run("req", "-new", "-key", f"{label}.key", "-out", f"{label}.csr",
                "-subj", f"/CN={label}.test", "-config", "tls.cnf")
            run("x509", "-req", "-in", f"{label}.csr", "-out", f"{label}.pem",
                "-CA", "ca.crt", "-CAkey", "ca.key", "-days", "1",
                "-extfile", "tls.cnf", "-extensions", "leaf")
    store = HttpsStore(path / "store", path / "ca.crt", openssl=openssl)
    original = store.inspect(LOOPBACK, path / "first.pem", path / "first.key")
    replacement = store.save(
        dict(host=LOOPBACK, key_mode="UPLOAD",
             certificate_pem=(path / "next.pem").read_text(),
             private_key_pem=(path / "next.key").read_text()),
        path / "first.pem", path / "first.key",
    )
    assert not original["checks"] and not replacement["checks"]
    assert original["fingerprint"] != replacement["fingerprint"]
    return original["fingerprint"], replacement["fingerprint"], store.paths(replacement["version"])


def _config(port, cert, key):
    return (
        "worker_processes 1;\n"
        "pid logs/private.pid;\n"
        "error_log logs/error.log notice;\n"
        "events { worker_connections 64; }\n"
        "http {\n"
        "    access_log off;\n"
        "    server {\n"
        f"        listen {LOOPBACK}:{port} ssl;\n"
        f"        server_name {LOOPBACK};\n"
        f'        ssl_certificate "{cert.as_posix()}";\n'
        f'        ssl_certificate_key "{key.as_posix()}";\n'
        '        location / { default_type application/json; return 200 \'{"status":"ok"}\'; }\n'
        "    }\n"
        "}\n"
    ).encode()


def _probe(port, authority):
    """Verify the certificate, actual leaf identity and HTTP response independently."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=authority)
    with socket.create_connection((LOOPBACK, port), timeout=2) as raw:
        with context.wrap_socket(raw, server_hostname=LOOPBACK) as peer:
            fingerprint = hashlib.sha256(peer.getpeercert(binary_form=True)).hexdigest()
            peer.sendall(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            with peer.makefile("rb") as reader:
                reply = reader.read(4096)
            assert reply.startswith(b"HTTP/1.1 200 ") and reply.endswith(b'{"status":"ok"}')
            return fingerprint


@contextmanager
def _isolated_nginx(path, port):
    source = Path(tempfile.gettempdir()) / "ops054-check-nginx/nginx-1.28.3/nginx.exe"
    exe = path / "nginx.exe"
    shutil.copyfile(source, exe)
    assert hashlib.sha256(exe.read_bytes()).hexdigest() == NGINX_SHA
    for directory in ("temp", "logs"):
        (path / directory).mkdir()
    pid = path / "logs/private.pid"
    command = [exe, "-p", path.as_posix() + "/", "-c", "nginx.conf"]
    options = dict(cwd=path, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    subprocess.run(command + ["-t"], check=True, timeout=10, **options)
    process = subprocess.Popen(command, **options)

    def signal(action):
        assert process.poll() is None and int(pid.read_text().strip()) == process.pid
        args = ["-t"] if action == "test" else ["-s", action]
        result = subprocess.run(command + args, timeout=10, **options)
        if result.returncode:
            raise ReleaseError("HTTPS_APPLY_FAILED")

    try:
        for _ in range(100):
            assert process.poll() is None
            try:
                if pid.exists() and _probe(port, path / "ca.crt"):
                    break
            except OSError:
                pass
            time.sleep(0.05)
        else:
            pytest.fail("Isolated nginx did not become ready")
        yield signal
    finally:
        if process.poll() is None:
            try:
                signal("quit")
                process.wait(timeout=8)
            except (AssertionError, OSError, subprocess.TimeoutExpired, ReleaseError):
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
        with socket.socket() as client:
            client.settimeout(1)
            assert client.connect_ex((LOOPBACK, port)) != 0


def test_safe_ingress_does_not_persist_url_or_forward_spoofed_peer():
    import http.client
    import http.server
    import threading

    seen = []

    class Upstream(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.headers["X-Real-IP"], self.headers["X-Forwarded-For"]))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with tempfile.TemporaryDirectory(prefix="remoteops-edge-") as folder:
        path = Path(folder)
        with socket.socket() as free:
            free.bind((LOOPBACK, 0))
            port = free.getsockname()[1]
        _issue_pair(path)
        template = (Path(__file__).parents[2] / "deploy/p2-003/nginx/remote-ops-p2-003.conf.template").read_text()
        proxy = template[template.index("map $http_upgrade"):].replace(
            "listen 443 ssl http2;", f"listen {LOOPBACK}:{port} ssl;"
        ).replace("/var/log/nginx/remote-ops.access.log", "logs/safe.log").replace(
            "/dev/null", "NUL"
        )
        with http.server.HTTPServer((LOOPBACK, 0), Upstream) as backend:
            for key, value in {
                "REMOTE_OPS_BROWSER_SERVER_NAME": LOOPBACK,
                "REMOTE_OPS_BROWSER_TLS_CERT_FILE": (path / "first.pem").as_posix(),
                "REMOTE_OPS_BROWSER_TLS_KEY_FILE": (path / "first.key").as_posix(),
                "REMOTE_OPS_INTERNAL_CA_FILE": (path / "ca.crt").as_posix(),
                "API_BIND_PORT": backend.server_port, "GATEWAY_BIND_PORT": backend.server_port,
                "GUACAMOLE_BIND_PORT": backend.server_port, "FRONTEND_BIND_PORT": backend.server_port,
            }.items():
                proxy = proxy.replace("__" + key + "__", str(value))
            base = _config(port, path / "first.pem", path / "first.key").decode()
            # Include a health response for the isolated server readiness check.
            proxy = proxy.replace("location = /api/health {", 'location = /api/health { return 200 \'{"status":"ok"}\';')
            (path / "nginx.conf").write_text(base.split("    server {")[0] + proxy + "\n}\n")
            thread = threading.Thread(target=backend.serve_forever, daemon=True)
            thread.start()
            try:
                with _isolated_nginx(path, port):
                    for route, status in (("/guacamole/PRIVATE?token=PRIVATE", 200),
                                          ("/p2-003e/acceptance", 404)):
                        conn = http.client.HTTPSConnection(
                            LOOPBACK, port, timeout=5,
                            context=ssl.create_default_context(cafile=str(path / "ca.crt")))
                        conn.request("GET", route, headers={"X-Forwarded-For": "192.0.2.1",
                                                            "X-Real-IP": "192.0.2.1",
                                                            "Referer": "https://example.test/PRIVATE"})
                        response = conn.getresponse()
                        assert response.status == status
                        response.read()
                        conn.close()
            finally:
                backend.shutdown()
                thread.join(timeout=3)
        assert seen == [(LOOPBACK, LOOPBACK)]
        logs = (path / "logs/safe.log").read_text()
        assert "route=desktop status=200" in logs and "route=disabled status=404" in logs
        assert not any(b"PRIVATE" in f.read_bytes() for f in (path / "logs").glob("*.log"))


def test_real_rotation_and_both_rollback_paths():
    from runtime_release.https_ingress import Nginx

    with tempfile.TemporaryDirectory(prefix="remoteops-https-loopback-") as folder:
        path = Path(folder)
        with socket.socket() as free:
            free.bind((LOOPBACK, 0))
            port = free.getsockname()[1]
        assert 1024 < port <= 65535
        ca = path / "ca.crt"
        earlier, newer, paths = _issue_pair(path)
        original = _config(port, path / "first.pem", path / "first.key")
        replacement = _config(port, *paths)
        config = path / "nginx.conf"
        config.write_bytes(original)
        with _isolated_nginx(path, port) as signal:
            actions = []

            def runner(action):
                assert action in {"test", "reload"}
                actions.append(action)
                signal(action)

            nginx = Nginx(config, ca, port=port, runner=runner)
            assert _probe(port, ca) == earlier
            nginx.rotate(original, replacement, LOOPBACK, newer, earlier)
            assert config.read_bytes() == replacement
            assert _probe(port, ca) == newer
            assert "test" in actions and "reload" in actions
            actions.clear()
            with pytest.raises(ReleaseError):
                nginx.rotate(replacement, original + b"invalid_directive;\n", LOOPBACK,
                             earlier, newer)
            assert "test" in actions
            assert config.read_bytes() == replacement
            assert _probe(port, ca) == newer
            actions.clear()
            with pytest.raises(ReleaseError):
                nginx.rotate(replacement, original, LOOPBACK, "0" * 64, newer)
            assert actions.count("reload") >= 2
            assert config.read_bytes() == replacement
            assert _probe(port, ca) == newer
