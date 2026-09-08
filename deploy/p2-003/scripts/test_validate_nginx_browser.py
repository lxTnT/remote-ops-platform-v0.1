from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).with_name("validate-nginx-browser.py")
SPEC = importlib.util.spec_from_file_location("validate_nginx_browser", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("cannot load Nginx browser validator")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

HTTP_TEMPLATE_PATH = Path(__file__).parents[1] / "nginx" / "remote-ops-p2-003-http.conf.template"
HTTPS_TEMPLATE_PATH = Path(__file__).parents[1] / "nginx" / "remote-ops-p2-003.conf.template"
PREFLIGHT_SCRIPT_PATH = Path(__file__).with_name("ubuntu-preflight.sh")
RUNTIME_VALIDATE_SCRIPT_PATH = Path(__file__).with_name("ubuntu-validate.sh")


def test_http_template_passes_current_browser_edge_validation() -> None:
    MODULE.validate(HTTP_TEMPLATE_PATH, mode="http")


def test_https_template_passes_future_browser_edge_validation() -> None:
    MODULE.validate(HTTPS_TEMPLATE_PATH, mode="https")


def test_http_template_is_rejected_for_https_mode() -> None:
    with pytest.raises(ValueError, match="HTTPS browser"):
        MODULE.validate(HTTP_TEMPLATE_PATH, mode="https")


def test_internal_tls_verification_cannot_be_disabled(tmp_path: Path) -> None:
    config_path = tmp_path / "nginx.conf"
    config_path.write_text(
        HTTP_TEMPLATE_PATH.read_text(encoding="utf-8").replace(
            "proxy_ssl_verify on;", "proxy_ssl_verify off;", 1
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="proxy_ssl_verify"):
        MODULE.validate(config_path, mode="http")


def test_internal_tls_upstreams_must_name_the_internal_ca_bundle(tmp_path: Path) -> None:
    config_path = tmp_path / "nginx.conf"
    config_path.write_text(
        HTTP_TEMPLATE_PATH.read_text(encoding="utf-8").replace(
            "proxy_ssl_trusted_certificate __REMOTE_OPS_INTERNAL_CA_FILE__;\n", "", 1
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="internal CA bundle"):
        MODULE.validate(config_path, mode="http")


def test_host_gates_call_the_selected_browser_contract() -> None:
    for script_path in (PREFLIGHT_SCRIPT_PATH, RUNTIME_VALIDATE_SCRIPT_PATH):
        script = script_path.read_text(encoding="utf-8")
        assert "validate-browser-origin.py" in script
        assert "validate-nginx-browser.py" in script
        assert "BROWSER_NGINX_CONFIG_FILE" in script
        assert "nginx -t" in script
