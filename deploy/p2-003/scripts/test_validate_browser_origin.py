from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).with_name("validate-browser-origin.py")
SPEC = importlib.util.spec_from_file_location("validate_browser_origin", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("cannot load browser-origin validator")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
COMPOSE_PATH = Path(__file__).parents[1] / "docker-compose.yml"
ENV_EXAMPLE_PATH = Path(__file__).parents[1] / ".env.example"
HTTP_NGINX_TEMPLATE_PATH = Path(__file__).parents[1] / "nginx" / "remote-ops-p2-003-http.conf.template"
HTTPS_NGINX_TEMPLATE_PATH = Path(__file__).parents[1] / "nginx" / "remote-ops-p2-003.conf.template"


def _write_env(
    tmp_path: Path,
    *,
    mode: str = "http",
    origin: str = "http://ops.test",
    template: str = "remote-ops-p2-003-http.conf.template",
) -> Path:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(
            [
                f"BROWSER_TRANSPORT_MODE={mode}",
                f"BROWSER_NGINX_TEMPLATE={template}",
                "BROWSER_NGINX_CONFIG_FILE=/etc/nginx/conf.d/remote-ops-p2-003.conf",
                f'APP_CORS_ORIGINS=["{origin}"]',
                f'GATEWAY_BROWSER_ALLOWED_ORIGINS=["{origin}"]',
                f"GATEWAY_GUACAMOLE_BROWSER_ORIGIN={origin}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return env_path


def test_preflight_accepts_explicit_http_transport_mode(tmp_path: Path) -> None:
    MODULE.validate(_write_env(tmp_path))


def test_preflight_accepts_future_https_transport_mode(tmp_path: Path) -> None:
    MODULE.validate(
        _write_env(
            tmp_path,
            mode="https",
            origin="https://ops.test",
            template="remote-ops-p2-003.conf.template",
        )
    )


def test_preflight_rejects_transport_mode_and_nginx_template_mismatch(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Nginx template"):
        MODULE.validate(
            _write_env(
                tmp_path,
                template="remote-ops-p2-003.conf.template",
            )
        )


def test_preflight_rejects_surrounding_whitespace_in_an_origin_value(tmp_path: Path) -> None:
    env_path = _write_env(tmp_path)
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace(
            "GATEWAY_GUACAMOLE_BROWSER_ORIGIN=http://ops.test",
            "GATEWAY_GUACAMOLE_BROWSER_ORIGIN=http://ops.test ",
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="surrounding whitespace"):
        MODULE.validate(env_path)


@pytest.mark.parametrize(
    "origin",
    [
        "https://ops.test",
        "http://user:pass@ops.test",
        "http://ops.test/path",
        "http://ops.test?query=1",
        "http://ops.test#fragment",
        "ftp://ops.test",
        "http://<approved-browser-origin>",
    ],
)
def test_preflight_rejects_origin_values_outside_the_selected_exact_origin(
    tmp_path: Path, origin: str
) -> None:
    with pytest.raises(ValueError):
        MODULE.validate(_write_env(tmp_path, origin=origin))


def test_preflight_rejects_unknown_transport_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="http or https"):
        MODULE.validate(_write_env(tmp_path, mode="ftp"))


def test_preflight_rejects_origin_drift_and_multiple_origins(tmp_path: Path) -> None:
    env_path = _write_env(tmp_path)
    content = env_path.read_text(encoding="utf-8")
    env_path.write_text(
        content.replace(
            'APP_CORS_ORIGINS=["http://ops.test"]',
            'APP_CORS_ORIGINS=["http://ops.test", "http://other.test"]',
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="exactly one origin"):
        MODULE.validate(env_path)

    env_path.write_text(
        content.replace(
            "GATEWAY_GUACAMOLE_BROWSER_ORIGIN=http://ops.test",
            "GATEWAY_GUACAMOLE_BROWSER_ORIGIN=http://other.test",
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="match exactly"):
        MODULE.validate(env_path)


def test_compose_propagates_one_browser_transport_mode_without_forcing_secure_cookies() -> None:
    compose = COMPOSE_PATH.read_text(encoding="utf-8")
    env_example = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    assert "BROWSER_TRANSPORT_MODE=http" in env_example
    assert (
        compose.count(
            "APP_BROWSER_TRANSPORT_MODE: ${BROWSER_TRANSPORT_MODE:?set BROWSER_TRANSPORT_MODE}"
        )
        == 8
    )
    assert (
        compose.count(
            "GATEWAY_BROWSER_TRANSPORT_MODE: ${BROWSER_TRANSPORT_MODE:?set BROWSER_TRANSPORT_MODE}"
        )
        == 3
    )
    assert 'GATEWAY_BROWSER_COOKIE_SECURE: "true"' not in compose


def test_http_nginx_template_is_current_edge_and_preserves_internal_tls() -> None:
    http_template = HTTP_NGINX_TEMPLATE_PATH.read_text(encoding="utf-8")
    https_template = HTTPS_NGINX_TEMPLATE_PATH.read_text(encoding="utf-8")

    assert "listen 80;" in http_template
    assert "listen 443 ssl" not in http_template
    assert "X-Forwarded-Proto https" not in http_template
    assert http_template.count("X-Forwarded-Proto http") == 6
    assert "proxy_pass https://127.0.0.1:__API_BIND_PORT__" in http_template
    assert "proxy_pass https://127.0.0.1:__GATEWAY_BIND_PORT__" in http_template
    assert http_template.count("proxy_ssl_verify on;") == 4

    assert "listen 443 ssl" in https_template
    assert "ssl_certificate" in https_template
