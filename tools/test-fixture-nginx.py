#!/usr/bin/env python3
"""Exercise the host fixture entrypoint with no host listeners or shared temp storage."""

import hashlib
import http.client
import http.server
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
import threading


def run(*args):
    subprocess.run(args, check=True, timeout=10, capture_output=True)


def main():
    script = Path(__file__).resolve().with_name("fixture-nginx.sh")
    run("sh", str(script), "--check-host")
    if len(sys.argv) == 1:
        raise SystemExit(
            subprocess.call(
                [
                    "unshare",
                    "--mount",
                    "--net",
                    "--propagation",
                    "private",
                    "--",
                    sys.executable,
                    __file__,
                    "isolated",
                ]
            )
        )
    # Do not trust an argv switch as proof of isolation.
    for ns in ("mnt", "net"):
        if os.path.samefile("/proc/self/ns/" + ns, "/proc/1/ns/" + ns):
            raise RuntimeError("missing namespace")
    run("ip", "link", "set", "lo", "up")
    run("mount", "-t", "tmpfs", "-o", "size=64m,mode=0755", "tmpfs", "/var/lib/nginx")
    locations = ["body", "proxy", "fastcgi", "uwsgi", "scgi"]
    paths = [Path("/var/lib/nginx") / x for x in locations]
    build = subprocess.check_output(["nginx", "-V"], stderr=subprocess.STDOUT).decode()
    if any("-temp-path=" + str(p) not in build for p in paths):
        raise RuntimeError("unsupported nginx layout")
    received = []

    class Receiver(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(hashlib.sha256(data).digest())
            self.send_response(204)
            self.end_headers()

    with (
        tempfile.TemporaryDirectory() as tmp,
        http.server.HTTPServer(("127.0.0.1", 18882), Receiver) as server,
    ):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        root = Path(tmp)
        common = """
        worker_processes 1;
        events {}
        http {
            access_log off;
            server {
                listen 127.0.0.1:PORT;
                location /guacamole/ {
                    client_max_body_size 0;
                    proxy_pass http://127.0.0.1:18882;
                }
            }
        }
        """

        def config(name, port, user=""):
            path = root / (name + ".conf")
            path.write_text(
                user
                + f"pid {root}/{name}.pid; error_log {root}/{name}.log;"
                + common.replace("PORT", str(port))
            )
            return ("-c", str(path))

        live = config("primary", 18880, "user www-data;")
        other = config("fixture", 18881)
        nginx = ("nginx", "-e", "stderr")
        safe = ("sh", str(script))
        payload = os.urandom(2 * 1024 * 1024 + 37)

        def upload(port, data, expected):
            before = len(received)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(
                    "POST", "/guacamole/api/session/tunnels/test/streams/0/sample", data
                )
                response = conn.getresponse()
                assert response.status == expected, response.status
                response.read()
            finally:
                conn.close()
            assert received[before:] == (
                [hashlib.sha256(data).digest()] if expected == 204 else []
            )

        run(*nginx, *live)
        try:
            upload(18880, payload, 204)
            run(*nginx, *other)
            run(*nginx, *other, "-s", "quit")
            assert all(
                p.stat().st_uid != pwd.getpwnam("www-data").pw_uid for p in paths
            )
            upload(18880, b"small", 204)
            upload(18880, payload, 500)
            assert "Permission denied" in (root / "primary.log").read_text()
            run(*nginx, *live, "-t")
            upload(18880, payload, 204)
            print(
                "REPRODUCED default temp ownership drift, small 204, large 500, restored 204"
            )

            def identity():
                return [
                    (
                        p.stat().st_ino,
                        p.stat().st_uid,
                        p.stat().st_gid,
                        p.stat().st_mode,
                    )
                    for p in paths
                ]

            baseline = identity()
            run(*safe, *other, "-t")
            run(*safe, *other)
            try:
                assert identity() == baseline
                upload(18881, payload, 204)
                upload(18880, payload, 204)
            finally:
                run(*safe, *other, "-s", "quit")
            upload(18880, payload, 204)
            assert baseline == identity()
            print("PASS isolated start/test/quit, five paths unchanged, SHA256 matched")
        finally:
            run(*nginx, *live, "-s", "quit")
            server.shutdown()


if __name__ == "__main__":
    main()
