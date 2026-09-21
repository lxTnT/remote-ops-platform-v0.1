from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_control_cli_uses_a_private_bounded_mysql_engine() -> None:
    source = (ROOT / "backend" / "app" / "cli.py").read_text(encoding="utf-8")
    factory = source.split("def _control_session_factory", 1)[1].split("\ndef ", 1)[0]
    assert "create_engine(" in factory
    assert "pool_timeout=2" in factory
    assert '"connect_timeout": 3' in factory
    assert '"read_timeout": 5' in factory
    assert '"write_timeout": 5' in factory
    assert "MYSQL_REQUIRED" in factory
    assert "from app.db.session import SessionLocal" not in source.split(
        "def _session_local", 1
    )[0]


def test_control_wrapper_uses_v2_phases_fingerprints_and_a_persistent_gate() -> None:
    wrapper = (
        ROOT / "deploy" / "p2-003" / "scripts" / "proxmox-refresh-control.sh"
    ).read_text(encoding="utf-8")
    for contract in (
        "proxmox-refresh-control-attestation-v2",
        "REMOTE_OPS_CONTROL_PHASE",
        "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT",
        "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID",
        "FLOCK ADVISORY WRITE",
        "stat.S_ISVTX",
        'Path("/var/lib/remote-ops")',
        '"proxmox-refresh-control"',
        '"inflight.json"',
        "os.replace(temporary, gate_file)",
        "os.fsync(directory_fd)",
        "CONTROL_COMMIT_UNKNOWN",
        "DRAIN_OWNER_ATTESTATION",
        'control_code = "CONTROL_COMMIT_UNKNOWN"',
        'mode == "drain"',
        'write_gate("DRAIN_INSPECT_STARTED")',
        'residual_present = marker in {"PRESENT", "MALFORMED"}',
        'if residual_present and action != "status":',
        "if rc == 124:",
        "DISABLE_DRAIN_CONFIRMED",
        "time.monotonic()",
    ):
        assert contract in wrapper
    assert "chmod 700 /run/lock" not in wrapper
    assert "chown root:root /run/lock" not in wrapper
    assert "proxmox_api_token" not in wrapper
    assert "APP_PROXMOX_CA_CERT_FILE" in wrapper


def test_deploy_and_rollback_share_the_lock_and_inherited_marker() -> None:
    deploy = (
        ROOT / "deploy" / "p2-003" / "scripts" / "ubuntu-deploy.sh"
    ).read_text(encoding="utf-8")
    for contract in (
        "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock",
        "FLOCK ADVISORY WRITE",
        "stat.S_ISVTX",
        "REMOTE_OPS_DEPLOY_INVOCATION_ID",
        "REMOTE_OPS_DEPLOY_DEADLINE_NS",
        '"$DEPLOY_GUARD_ACTION" == rollback',
        '"$requested_action" == deploy',
        "pass_fds",
        'run_bounded 300 docker load --input',
        'run_bounded 180 docker compose',
        'run_bounded 1800 bash',
        'deploy_guard_update "ROLLBACK_STARTED"',
        "os.replace(temporary, marker)",
        "os.fsync(fd)",
        '[[ -f "$DEPLOY_LOCK_PATH" && ! -L "$DEPLOY_LOCK_PATH" ]]',
    ):
        assert contract in deploy
    assert "chmod 700 /run/lock" not in deploy
    assert "chown root:root /run/lock" not in deploy
