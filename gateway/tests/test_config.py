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
        "browser_allowed_origins": ["https://ops.test"],
        "guacamole_browser_origin": "https://ops.test",
    }
    values.update(overrides)
    return Settings(**values)


def test_controlled_browser_origins_are_explicit_and_equal() -> None:
    settings = _settings()
    assert str(settings.browser_allowed_origins[0]).rstrip("/") == "https://ops.test"
    assert str(settings.guacamole_browser_origin).rstrip("/") == "https://ops.test"


@pytest.mark.parametrize(
    "overrides",
    [
        {"browser_allowed_origins": [], "guacamole_browser_origin": None},
        {"browser_allowed_origins": ["http://ops.test"]},
        {"browser_allowed_origins": ["https://ops.test"], "guacamole_browser_origin": "https://other.test"},
        {"browser_allowed_origins": ["https://ops.test/path"]},
    ],
)
def test_controlled_browser_origins_fail_closed(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="browser origin"):
        _settings(**overrides)
