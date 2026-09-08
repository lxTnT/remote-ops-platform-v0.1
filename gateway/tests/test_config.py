import pytest
from pydantic import AnyHttpUrl, SecretStr, ValidationError

from app.config import Settings


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "database_url": SecretStr("sqlite://"),
        "api_base_url": AnyHttpUrl("https://api.test"),
        "gateway_key": SecretStr("gateway-secret-test-01"),
        "control_key": SecretStr("control-secret-test-02"),
        "event_key": SecretStr("event-secret-test-03"),
        "environment": "controlled",
        "browser_transport_mode": "https",
        "browser_allowed_origins": ["https://ops.test"],
        "guacamole_browser_origin": "https://ops.test",
    }
    values.update(overrides)
    return Settings(**values)


def test_controlled_browser_origins_are_explicit_and_equal() -> None:
    settings = _settings()
    assert str(settings.browser_allowed_origins[0]).rstrip("/") == "https://ops.test"
    assert str(settings.guacamole_browser_origin).rstrip("/") == "https://ops.test"


def test_controlled_browser_origins_accept_explicit_http_transport_mode() -> None:
    settings = _settings(
        browser_transport_mode="http",
        browser_allowed_origins=["http://ops.test"],
        guacamole_browser_origin="http://ops.test",
    )

    assert settings.browser_transport_mode == "http"
    assert str(settings.browser_allowed_origins[0]).rstrip("/") == "http://ops.test"
    assert str(settings.guacamole_browser_origin).rstrip("/") == "http://ops.test"


def test_browser_transport_mode_derives_browser_cookie_security() -> None:
    http_settings = _settings(
        browser_transport_mode="http",
        browser_allowed_origins=["http://ops.test"],
        guacamole_browser_origin="http://ops.test",
    )
    https_settings = _settings()

    assert http_settings.browser_cookie_secure is False
    assert https_settings.browser_cookie_secure is True


@pytest.mark.parametrize(
    ("browser_transport_mode", "browser_cookie_secure"),
    [("http", True), ("https", False)],
)
def test_browser_transport_mode_rejects_conflicting_browser_cookie_security(
    browser_transport_mode: str,
    browser_cookie_secure: bool,
) -> None:
    with pytest.raises(ValidationError, match="GATEWAY_BROWSER_COOKIE_SECURE"):
        _settings(
            browser_transport_mode=browser_transport_mode,
            browser_allowed_origins=[f"{browser_transport_mode}://ops.test"],
            guacamole_browser_origin=f"{browser_transport_mode}://ops.test",
            browser_cookie_secure=browser_cookie_secure,
        )


def test_ticket_ttl_defaults_to_the_launch_contract_window() -> None:
    settings = _settings()
    assert settings.browser_ticket_ttl_seconds == 300
    assert settings.browser_ticket_ttl_seconds <= settings.launch_ttl_seconds


def test_ticket_ttl_cannot_exceed_launch_ttl() -> None:
    with pytest.raises(ValidationError, match="browser ticket TTL"):
        _settings(launch_ttl_seconds=120, browser_ticket_ttl_seconds=121)


def test_browser_session_reaper_defaults_are_bounded() -> None:
    settings = _settings()
    assert settings.browser_session_reap_grace_seconds == 60
    assert settings.browser_session_reap_interval_seconds == 30


@pytest.mark.parametrize(
    "overrides",
    [
        {"browser_allowed_origins": [], "guacamole_browser_origin": None},
        {"browser_allowed_origins": ["http://ops.test"]},
        {
            "browser_allowed_origins": ["https://ops.test"],
            "guacamole_browser_origin": "https://other.test",
        },
        {"browser_allowed_origins": ["https://ops.test/path"]},
    ],
)
def test_controlled_browser_origins_fail_closed(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="browser origin"):
        _settings(**overrides)
