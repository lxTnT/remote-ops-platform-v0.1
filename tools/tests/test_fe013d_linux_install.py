"""Opt-in Linux namespace proof for the FE-013D root installer.

The installer writes fixed paths under ``/etc`` and ``/run/lock``.  This test
executes it only in a private mount namespace where those paths are bind
mounted to synthetic directories.  The systemctl executable is a local stub;
no real service manager, account database, host lock, or package is changed.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from test_runtime_release_bootstrap import package as _bootstrap_package  # noqa: E402

UNIT_NAME = "remote-ops-resource-onboarding.service"
SOCKET_GID = 1001
HIGH_LOCK = "remote-ops-v2-operations.lock"
CONTROL_LOCK = "remote-ops-p2-003-proxmox-refresh-control.lock"

pytestmark = pytest.mark.skipif(
    os.name != "posix"
    or not hasattr(os, "geteuid")
    or os.geteuid() != 0
    or os.environ.get("FE013D_TEST_INSTALL_NAMESPACE") != "1",
    reason="Linux root mount-namespace installer evidence requires FE013D_TEST_INSTALL_NAMESPACE=1",
)


@pytest.fixture
def package(tmp_path: Path):
    """Expose the bootstrap package generator as a local, visible fixture."""

    generator = _bootstrap_package.__wrapped__(tmp_path)
    try:
        value = next(generator)
    except StopIteration as exc:
        raise AssertionError("bootstrap package fixture yielded no package") from exc
    try:
        yield value
    finally:
        try:
            next(generator)
        except StopIteration:
            pass
        else:
            raise AssertionError("bootstrap package fixture yielded more than once")


def _profile_values(
    *,
    runtime_root: Path,
    profile_source: Path,
    socket_parent: Path,
    socket_path: Path,
    job_root: Path,
    registry_root: Path,
    catalog_path: Path,
    docker_path: Path,
    source_commit: str,
) -> dict[str, object]:
    """Build the frozen profile shape with only synthetic paths and values."""

    from runtime_release.onboarding_service import _PROFILE_KEYS

    values: dict[str, object] = {
        "version": 1,
        "socket_path": str(socket_path),
        "job_root": str(job_root),
        "hmac_key_path": str(job_root / "hmac.key"),
        "registry_root": str(registry_root),
        "runtime_root": str(runtime_root),
        "environment": "synthetic",
        "source_commit": source_commit,
        "catalog_path": str(catalog_path),
        "api_project": "synthetic",
        "api_working_dir": str(runtime_root),
        "api_uid": 0,
        "api_gid": 0,
        "socket_gid": SOCKET_GID,
        "provider_values": {},
        "pve_host_mapping": {},
        "docker": str(docker_path),
    }
    assert set(values) == set(_PROFILE_KEYS)
    profile_source.write_bytes(json.dumps(values, sort_keys=True, separators=(",", ":")).encode() + b"\n")
    profile_source.chmod(0o600)
    return values


def _write_namespace_fixture(root: Path, *, lock_root: Path, taskbin: Path, systemctl_log: Path) -> Path:
    """Create synthetic /etc, /run/lock, and a non-effecting systemctl stub."""

    etc = root / "etc"
    (etc / "systemd/system").mkdir(parents=True, mode=0o755)
    etc.chmod(0o755)
    (etc / "passwd").write_text(
        "root:x:0:0:root:/root:/bin/bash\n"
        "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n",
        encoding="utf-8",
    )
    (etc / "group").write_text("root:x:0:\nremoteops-socket:x:1001:\n", encoding="utf-8")
    for path in (etc / "passwd", etc / "group"):
        path.chmod(0o644)

    lock_root.mkdir(mode=0o755)
    for name in (HIGH_LOCK, CONTROL_LOCK):
        lock = lock_root / name
        lock.write_bytes(b"synthetic-existing-lock\n")
        lock.chmod(0o600)

    taskbin.mkdir(mode=0o755)
    stub = taskbin / "systemctl"
    stub.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$SYSTEMCTL_LOG\"\n"
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    systemctl_log.write_bytes(b"")
    systemctl_log.chmod(0o600)
    return etc


def _q(value: Path | str) -> str:
    return shlex.quote(str(value))


def _namespace_script(
    *,
    etc: Path,
    lock_root: Path,
    taskbin: Path,
    systemctl_log: Path,
    installer: Path,
    profile: dict[str, object],
    job_root: Path,
) -> str:
    """Render the child script that runs exclusively inside unshare(1)."""

    args = [
        "install",
        "--runtime-root",
        profile["runtime_root"],
        "--profile-source",
        profile["profile_source"],
        "--source-commit",
        profile["source_commit"],
        "--socket-parent",
        profile["socket_parent"],
        "--socket-path",
        profile["socket_path"],
        "--job-root",
        profile["job_root"],
        "--registry-root",
        profile["registry_root"],
        "--environment",
        profile["environment"],
        "--api-project",
        profile["api_project"],
        "--api-working-dir",
        profile["api_working_dir"],
        "--api-uid",
        profile["api_uid"],
        "--api-gid",
        profile["api_gid"],
        "--socket-gid",
        profile["socket_gid"],
        "--catalog-path",
        profile["catalog_path"],
    ]
    command = " ".join(_q(value) for value in [installer, *args])
    return f"""#!/usr/bin/env bash
set -euo pipefail
/bin/mount --make-rprivate /
/bin/mount --bind {_q(etc)} /etc
/bin/mount --bind {_q(lock_root)} /run/lock
export SYSTEMCTL_LOG={_q(systemctl_log)}
export PATH={_q(taskbin)}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
/bin/bash {command}
mkdir -p {_q(job_root / 'fence')}
printf '%s\\n' synthetic-job > {_q(job_root / 'job-marker')}
printf '%s\\n' synthetic-fence > {_q(job_root / 'fence' / 'marker')}
printf '%s\\n' ROLLBACK_MARKER >> "$SYSTEMCTL_LOG"
/bin/bash {_q(installer)} rollback
"""


def _run_namespace(script: Path) -> subprocess.CompletedProcess[str]:
    if shutil.which("unshare") is None:
        pytest.skip("unshare is unavailable; no host-namespace fallback is allowed")
    try:
        result = subprocess.run(
            ["unshare", "--mount", "--fork", "--", "/bin/bash", str(script)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except PermissionError as exc:
        pytest.skip(f"BLOCKED: mount namespace permission denied: {exc}")
    except subprocess.TimeoutExpired as exc:
        raise AssertionError("installer namespace test exceeded bounded timeout") from exc
    blocked = ("operation not permitted", "permission denied", "unshare failed")
    if result.returncode != 0 and any(item in result.stderr.lower() for item in blocked):
        pytest.skip(f"BLOCKED: unshare/mount namespace unavailable: {result.stderr.strip()[-400:]}")
    return result


def _assert_root_mode(path: Path, mode: int) -> None:
    info = path.lstat()
    assert info.st_uid == 0
    assert stat.S_IMODE(info.st_mode) == mode


def test_linux_namespace_installer_renders_and_rolls_back_without_host_effects(tmp_path: Path, package) -> None:
    """Run the actual installer and unit renderer inside a private mount namespace."""

    from runtime_release.onboarding_service import _PROFILE_KEYS

    package_root = package.root
    registry_root = package.registry
    source_commit = package.revision.source.source_commit
    installer = package_root / "scripts/resource-onboarding-install.sh"
    assert installer.is_file()
    namespace_root = tmp_path / "namespace"
    namespace_root.mkdir(mode=0o700)
    etc = namespace_root / "etc"
    lock_root = namespace_root / "locks"
    taskbin = namespace_root / "taskbin"
    systemctl_log = namespace_root / "systemctl.log"
    _write_namespace_fixture(namespace_root, lock_root=lock_root, taskbin=taskbin, systemctl_log=systemctl_log)

    installed_root = tmp_path / "installed"
    socket_parent = installed_root / "socket"
    socket_path = socket_parent / "control.sock"
    job_root = installed_root / "jobs"
    profile_source = tmp_path / "profile-source.json"
    docker_path = tmp_path / "synthetic-docker"
    profile = _profile_values(
        runtime_root=package_root,
        profile_source=profile_source,
        socket_parent=socket_parent,
        socket_path=socket_path,
        job_root=job_root,
        registry_root=registry_root,
        catalog_path=package.inputs / "catalog.properties",
        docker_path=docker_path,
        source_commit=source_commit,
    )
    profile["profile_source"] = str(profile_source)
    profile["socket_parent"] = str(socket_parent)
    script = tmp_path / "run-installer-in-namespace.sh"
    script.write_text(
        _namespace_script(
            etc=etc,
            lock_root=lock_root,
            taskbin=taskbin,
            systemctl_log=systemctl_log,
            installer=installer,
            profile=profile,
            job_root=job_root,
        ),
        encoding="utf-8",
        newline="\n",
    )
    script.chmod(0o700)
    result = _run_namespace(script)
    assert result.returncode == 0, f"namespace installer failed\nstdout={result.stdout}\nstderr={result.stderr}"

    installed_profile = etc / "remote-ops/resource-onboarding/profile.json"
    rendered_unit = etc / "systemd/system" / UNIT_NAME
    _assert_root_mode(installed_profile, 0o600)
    _assert_root_mode(profile_source, 0o600)
    _assert_root_mode(job_root, 0o700)
    _assert_root_mode(socket_parent, 0o710)
    assert socket_parent.lstat().st_gid == SOCKET_GID
    _assert_root_mode(lock_root / HIGH_LOCK, 0o600)
    _assert_root_mode(lock_root / CONTROL_LOCK, 0o600)
    assert set(json.loads(installed_profile.read_text(encoding="utf-8"))) == set(
        _PROFILE_KEYS
    )
    assert json.loads(installed_profile.read_text(encoding="utf-8")) == {
        key: value for key, value in profile.items() if key in _PROFILE_KEYS
    }

    unit = rendered_unit.read_text(encoding="utf-8")
    assert "@" not in unit
    assert (
        f"ExecStart={package_root}/scripts/remoteops resource-onboarding-host "
        "--profile /etc/remote-ops/resource-onboarding/profile.json"
    ) in unit
    expected_ro = (
        f"ReadOnlyPaths={package_root}/scripts {package_root}/templates {package_root}/offline-images "
        f"{package_root}/VERSION.json {package_root}/SOURCE-COMMIT.txt {package_root}/MANIFEST-SHA256.txt "
        f"{package_root}/RELEASE-NOTES.md /etc/remote-ops/resource-onboarding"
    )
    expected_rw = (
        f"ReadWritePaths={job_root} {socket_parent} {registry_root} {package_root} "
        f"/run/lock/{HIGH_LOCK} /run/lock/{CONTROL_LOCK}"
    )
    assert expected_ro in unit
    assert expected_rw in unit
    _assert_root_mode(rendered_unit, 0o644)

    assert (job_root / "job-marker").read_text(encoding="utf-8").strip() == "synthetic-job"
    assert (job_root / "fence/marker").read_text(encoding="utf-8").strip() == "synthetic-fence"
    calls = systemctl_log.read_text(encoding="utf-8").splitlines()
    assert "daemon-reload" in calls
    assert f"enable --now {UNIT_NAME}" in calls
    marker = calls.index("ROLLBACK_MARKER")
    assert calls[marker + 1 :] == [f"disable --now {UNIT_NAME}", f"reset-failed {UNIT_NAME}"]
    assert not any("rm" in call.lower() or "start" == call.split(" ", 1)[0] for call in calls[marker + 1 :])
