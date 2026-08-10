import json
import subprocess
import sys
from pathlib import Path


SCRIPT = (
    Path(__file__).parents[2]
    / "deploy"
    / "p2-003"
    / "scripts"
    / "validate-browser-origin.py"
)
TEMPLATE = "https://<approved-browser-origin>"


def run_validator(tmp_path: Path, *, cors: object, allowed: object, guacamole: str) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                f"APP_CORS_ORIGINS={json.dumps(cors, separators=(',', ':'))}",
                f"GATEWAY_BROWSER_ALLOWED_ORIGINS={json.dumps(allowed, separators=(',', ':'))}",
                f"GATEWAY_GUACAMOLE_BROWSER_ORIGIN={guacamole}",
            ]
        ),
        encoding="utf-8",
    )
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(env_file)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_browser_origin_validator_accepts_one_exact_https_origin(tmp_path: Path) -> None:
    result = run_validator(
        tmp_path,
        cors=["https://ops.test"],
        allowed=["https://ops.test"],
        guacamole="https://ops.test",
    )
    assert result.returncode == 0, result.stderr


def test_browser_origin_validator_rejects_template_placeholder(tmp_path: Path) -> None:
    result = run_validator(tmp_path, cors=[TEMPLATE], allowed=[TEMPLATE], guacamole=TEMPLATE)
    assert result.returncode != 0
    assert TEMPLATE not in result.stderr


def test_browser_origin_validator_rejects_empty_list(tmp_path: Path) -> None:
    result = run_validator(tmp_path, cors=[], allowed=[], guacamole="")
    assert result.returncode != 0
    assert "exactly one" in result.stderr


def test_browser_origin_validator_rejects_mismatch_and_non_https(tmp_path: Path) -> None:
    mismatch = run_validator(
        tmp_path,
        cors=["https://ops.test"],
        allowed=["https://other.test"],
        guacamole="https://ops.test",
    )
    assert mismatch.returncode != 0
    assert "must match exactly" in mismatch.stderr

    non_https = run_validator(
        tmp_path,
        cors=["http://ops.test"],
        allowed=["http://ops.test"],
        guacamole="http://ops.test",
    )
    assert non_https.returncode != 0
    assert "HTTPS" in non_https.stderr


def test_p2_003_template_has_no_real_browser_origin() -> None:
    template = (SCRIPT.parents[1] / ".env.example").read_text(encoding="utf-8")
    assert 'APP_CORS_ORIGINS=["https://<approved-browser-origin>"]' in template
    assert 'GATEWAY_BROWSER_ALLOWED_ORIGINS=["https://<approved-browser-origin>"]' in template
    assert "GATEWAY_GUACAMOLE_BROWSER_ORIGIN=https://<approved-browser-origin>" in template


def test_compose_does_not_default_browser_origins_to_empty() -> None:
    compose = (SCRIPT.parents[1] / "docker-compose.yml").read_text(encoding="utf-8")
    for key in (
        "APP_CORS_ORIGINS",
        "GATEWAY_BROWSER_ALLOWED_ORIGINS",
        "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
    ):
        assert f"${{{key}:?set {key}}}" in compose
        assert f"${{{key}:-[]}}" not in compose
