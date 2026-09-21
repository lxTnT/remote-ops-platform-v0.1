"""Offline static contract checks for the FE-012-20 refresh worker."""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
COMPOSE = ROOT / "deploy" / "p2-003" / "docker-compose.yml"
ENV_EXAMPLE = ROOT / "deploy" / "p2-003" / ".env.example"
VALIDATOR = ROOT / "tools" / "validate-p2-003d.ps1"


def _worker_block(text: str) -> str:
    match = re.search(r"(?ms)^  proxmox-refresh-worker:\n.*?(?=^  gateway-db:\n)", text)
    assert match is not None
    return match.group(0)


def _replace_worker_fragment(compose: str, old: str, new: str) -> str:
    worker = _worker_block(compose)
    mutated = worker.replace(old, new, 1)
    assert mutated != worker
    return compose.replace(worker, mutated, 1)


def _worker_contract(block: str) -> bool:
    required = (
        r'command: \["python", "-m", "app\.tasks\.proxmox_refresh_scheduler"\]',
        r"(?m)^    stop_grace_period: 5s$",
        r"(?m)^      start_period: 45s$",
        (
            r"(?m)^      app-db:\n        gw_priority: 0\n"
            r"      proxmox-egress:\n        gw_priority: 100$"
        ),
        r"secrets: \[app_db_password, proxmox_api_token, proxmox_ca_bundle\.crt\]",
        (
            r"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED: "
            r"\$\{APP_PROXMOX_BACKGROUND_REFRESH_ENABLED:-false\}"
        ),
    )
    if any(re.search(pattern, block) is None for pattern in required):
        return False
    if re.search(r"(?m)^    (ports|volumes):|docker\.sock", block):
        return False
    return (
        re.search(r"(?i)gateway|feishu|guacamole|rdp-egress|app_gateway_key|app_control_key", block)
        is None
    )


def _run_actual_worker_validator(compose_text: str, expected: bool) -> None:
    """Run only the production worker validator function, without Docker."""

    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is unavailable")

    script = r"""
$validatorText = Get-Content -Raw -LiteralPath $env:FE012_VALIDATOR
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput(
    $validatorText,
    [ref]$tokens,
    [ref]$parseErrors
)
if (@($parseErrors).Count -ne 0) { throw 'validator parser reported errors' }
$functionAst = @($ast.FindAll(
    { param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Test-ProxmoxRefreshWorkerTopology'
    },
    $true
)) | Select-Object -First 1
if ($null -eq $functionAst) { throw 'worker validator function is missing' }
. ([scriptblock]::Create($functionAst.Extent.Text))
$composeText = Get-Content -Raw -LiteralPath $env:FE012_COMPOSE
$actual = [bool](Test-ProxmoxRefreshWorkerTopology -Text $composeText)
$expected = [bool]::Parse($env:FE012_EXPECT_PASS)
if ($actual -ne $expected) { throw "unexpected validator result: $actual" }
"""

    with tempfile.TemporaryDirectory(prefix="fe01220-validator-") as temp_dir:
        compose_path = Path(temp_dir) / "docker-compose.yml"
        compose_path.write_text(compose_text, encoding="utf-8")
        environment = os.environ.copy()
        environment.update(
            {
                "FE012_VALIDATOR": str(VALIDATOR),
                "FE012_COMPOSE": str(compose_path),
                "FE012_EXPECT_PASS": str(expected).lower(),
            }
        )
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    if result.returncode != 0:
        diagnostics = "\n".join(
            value.strip()[-2000:] for value in (result.stdout, result.stderr) if value
        )
        pytest.fail(f"production worker validator invocation failed: {diagnostics}")


def test_refresh_worker_static_contract_and_negative_cases() -> None:
    compose = COMPOSE.read_text(encoding="utf-8")
    worker = _worker_block(compose)
    assert _worker_contract(worker)

    # The production validator owns these topology decisions.  Use its AST
    # extracted function for both the positive case and each negative seam;
    # the local regex above only checks the readable static contract.
    _run_actual_worker_validator(compose, expected=True)
    missing_health_environment = _replace_worker_fragment(
        compose,
        '"CMD", "/usr/local/bin/remote-ops-runtime-env", "python"',
        '"CMD", "python"',
    )
    _run_actual_worker_validator(missing_health_environment, expected=False)
    assert not _worker_contract(worker.replace("start_period: 45s", "start_period: 20s"))
    assert not _worker_contract(
        worker.replace(
            "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED:-false",
            "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED:-true",
        )
    )

    missing_egress = _replace_worker_fragment(
        compose,
        "      proxmox-egress:\n        gw_priority: 100\n",
        "",
    )
    assert not _worker_contract(_worker_block(missing_egress))
    _run_actual_worker_validator(missing_egress, expected=False)

    gateway_secret = _replace_worker_fragment(
        compose,
        "secrets: [app_db_password, proxmox_api_token, proxmox_ca_bundle.crt]",
        "secrets: [app_db_password, proxmox_api_token, proxmox_ca_bundle.crt, gateway_tls_ca]",
    )
    assert not _worker_contract(_worker_block(gateway_secret))
    _run_actual_worker_validator(gateway_secret, expected=False)

    gateway_network = _replace_worker_fragment(
        compose,
        "    secrets: [app_db_password, proxmox_api_token, proxmox_ca_bundle.crt]\n",
        (
            "    gateway: true\n"
            "    secrets: [app_db_password, proxmox_api_token, proxmox_ca_bundle.crt]\n"
        ),
    )
    assert not _worker_contract(_worker_block(gateway_network))
    _run_actual_worker_validator(gateway_network, expected=False)

    published_port = _replace_worker_fragment(
        compose,
        "    stop_grace_period: 5s\n",
        '    ports: ["8080:8080"]\n    stop_grace_period: 5s\n',
    )
    assert not _worker_contract(_worker_block(published_port))
    _run_actual_worker_validator(published_port, expected=False)


def test_refresh_worker_template_and_validator_static_seam() -> None:
    env_text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for variable in (
        "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
        "APP_PROXMOX_BACKGROUND_REFRESH_TARGET_SECONDS",
        "APP_PROXMOX_BACKGROUND_REFRESH_REQUEST_TIMEOUT_SECONDS",
        "APP_PROXMOX_BACKGROUND_REFRESH_CONCURRENCY",
    ):
        assert re.search(rf"(?m)^{re.escape(variable)}=", env_text)

    validator_text = VALIDATOR.read_text(encoding="utf-8")
    match = re.search(
        r"(?ms)^function Test-ProxmoxRefreshWorkerTopology.*?(?=^function Test-ProxmoxTopology)",
        validator_text,
    )
    assert match is not None
    seam = match.group(0)
    for contract in (
        r"app\.tasks\.proxmox_refresh_scheduler",
        "stop_grace_period",
        "proxmox_api_token",
        r"proxmox_ca_bundle\.crt",
        "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
        "ports:",
        "docker.sock",
        "gateway",
        "feishu",
        "--health",
    ):
        assert contract in seam


def _service_block(text: str, name: str) -> str:
    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\s*$\n(.*?)(?=^  [A-Za-z0-9_-]+:\s*$|\Z)",
        text,
    )
    assert match is not None, f"missing Compose service {name}"
    return match.group(1)


def test_admin_cli_uses_api_image_and_only_backend_database() -> None:
    compose = COMPOSE.read_text(encoding="utf-8")
    api = _service_block(compose, "api")
    admin = _service_block(compose, "admin-cli")
    image_setting = "image: " + "$" + "{API_IMAGE:?set API_IMAGE}"

    assert re.search(rf"(?m)^    {re.escape(image_setting)}\s*$", api)
    assert re.search(rf"(?m)^    {re.escape(image_setting)}\s*$", admin)
    assert 'profiles: ["admin"]' in admin
    assert "secrets: [app_db_password]" in admin
    assert "networks: [app-db]" in admin
    assert "depends_on:" in admin and "app-mysql: {condition: service_healthy}" in admin
    assert "proxmox_api_token" not in admin
    assert "proxmox_ca_bundle.crt" not in admin
    assert "gateway-db" not in admin
    assert "gateway-migrate" not in admin
    assert "/var/run/docker.sock" not in admin


def test_admin_cli_does_not_depend_on_gateway_startup() -> None:
    admin = _service_block(COMPOSE.read_text(encoding="utf-8"), "admin-cli")
    assert "gateway-db" not in admin
    assert "gateway-migrate" not in admin
    assert "gateway:" not in admin
