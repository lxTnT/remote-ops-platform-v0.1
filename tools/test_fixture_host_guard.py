"""Offline checks. Never invoke a real nginx binary or a remote host."""

import shutil
import subprocess
from pathlib import Path


def test_deployed_host_refuses_every_entrypoint(tmp_path):
    original = Path(__file__).with_name("fixture-nginx.sh").read_text()
    assert original.count("registry=/etc/remote-ops/environments") == 1
    script = tmp_path / "guard.sh"
    script.write_bytes(
        original.replace("registry=/etc/remote-ops/environments", "registry=./registry")
        .replace("/usr/sbin/nginx", "./does-not-exist")
        .encode()
    )
    shell = shutil.which("sh") or "C:/Program Files/Git/bin/bash.exe"

    def invoke(*args):
        return subprocess.run(
            [shell, "guard.sh", *args], cwd=tmp_path, capture_output=True, timeout=5
        )

    assert invoke("--check-host").returncode == 0
    (tmp_path / "registry").mkdir()
    for args in (
        ["--check-host"],
        ["-c", "/fixture.conf"],
        ["-c", "/fixture.conf", "-t"],
        ["-c", "/fixture.conf", "-T"],
        ["-c", "/fixture.conf", "-s", "quit"],
    ):
        result = invoke(*args)
        assert result.returncode == 78
        assert result.stderr.strip() == b"DEPLOYED_HOST_FORBIDDEN"
