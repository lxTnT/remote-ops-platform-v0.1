"""Static contract checks for the root service/profile installation seam."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
INSTALLER = ROOT / "deploy/p2-003/scripts/resource-onboarding-install.sh"
UNIT = ROOT / "deploy/p2-003/systemd/remote-ops-resource-onboarding.service"


def test_installer_is_bounded_and_does_not_create_accounts_or_clean_jobs():
    text = INSTALLER.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    assert "useradd" not in text and "groupadd" not in text and "adduser" not in text
    assert "rm -rf" not in text
    assert "--socket-gid" in text and "getent group" not in text
    assert "scripts/p2-003e-generate-catalog.py" in text
    assert "0700" in text and "0710" in text and "0600" in text
    assert "systemctl disable --now" in text
    assert "job_root" in text and "profile_path" in text
    assert "/run/lock/remote-ops-v2-operations.lock" in text
    assert "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock" in text
    assert "info.st_nlink != 1" in text and "SHARED_LOCK_MISSING" in text


def test_systemd_unit_uses_verified_runtime_and_profile_without_api_user_creation():
    text = UNIT.read_text(encoding="utf-8")
    assert "User=root" in text and "Group=root" in text
    assert "UMask=0077" in text
    assert "scripts/remoteops resource-onboarding-host --profile @PROFILE_PATH@" in text
    assert "runtime-layout.py" in text and "--expected-source @SOURCE_COMMIT@" in text
    assert "@JOB_ROOT@" in text and "@SOCKET_PARENT@" in text and "@PROFILE_DIR@" in text and "@REGISTRY_ROOT@" in text
    assert "ReadWritePaths=" in text and "@RUNTIME_ROOT@" in text
    assert "/run/lock/remote-ops-v2-operations.lock" in text
    assert "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock" in text
    assert "@RUNTIME_ROOT@/scripts" in text and "@RUNTIME_ROOT@/MANIFEST-SHA256.txt" in text
    assert "Restart=on-failure" in text
    assert "ExecStart=" in text


def test_systemd_template_renders_string_commit_and_dynamic_write_paths(tmp_path: Path):
    text = UNIT.read_text(encoding="utf-8")
    replacements = {
        "@RUNTIME_ROOT@": "/opt/remote-ops-platform/v-test",
        "@PROFILE_PATH@": "/etc/remote-ops/resource-onboarding/profile.json",
        "@SOURCE_COMMIT@": "a" * 40,
        "@JOB_ROOT@": "/var/lib/remote-ops/resource-onboarding",
        "@SOCKET_PARENT@": "/var/lib/remote-ops/resource-onboarding/socket",
        "@PROFILE_DIR@": "/etc/remote-ops/resource-onboarding",
        "@REGISTRY_ROOT@": "/etc/remote-ops/environments",
        "@ASSET_PROJECT@": "synthetic",
    }
    rendered = text
    for old, new in replacements.items():
        rendered = rendered.replace(old, new)
    assert "@" not in rendered
    assert "ExecStart=/opt/remote-ops-platform/v-test/scripts/remoteops resource-onboarding-host" in rendered
    assert "--expected-source " + "a" * 40 in rendered
    assert "/etc/remote-ops/environments" in rendered
    target = tmp_path / "remote-ops-resource-onboarding.service"
    target.write_text(rendered, encoding="utf-8", newline="\n")
    assert target.read_bytes().count(b"\r") == 0


def test_runtime_root_dynamic_files_support_atomic_parent_rename(tmp_path: Path):
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(mode=0o700)
    target = runtime_root / ".env"
    temporary = runtime_root / ".env.tmp"
    temporary.write_bytes(b"APP_RESOURCE_ONBOARDING_ENABLED=true\n")
    temporary.replace(target)
    assert target.read_bytes().startswith(b"APP_RESOURCE_ONBOARDING_ENABLED=true")
    assert not temporary.exists()


def test_profile_contract_includes_numeric_socket_gid_and_non_secret_bindings():
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    from runtime_release.onboarding_service import _PROFILE_KEYS

    assert "socket_gid" in _PROFILE_KEYS
    assert "provider_values" in _PROFILE_KEYS
    assert "pve_host_mapping" in _PROFILE_KEYS
    assert "password" not in _PROFILE_KEYS
    assert "token" not in _PROFILE_KEYS


@pytest.mark.skipif(os.name != "posix", reason="bash/systemd syntax is Linux-only")
def test_installer_shell_syntax():
    import subprocess

    result = subprocess.run(["bash", "-n", str(INSTALLER)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
