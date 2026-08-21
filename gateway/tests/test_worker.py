from __future__ import annotations

import logging

from pydantic import SecretStr

from app.config import Settings
from app.worker import run_reaper_once


class _Store:
    def __init__(self, count: int) -> None:
        self.count = count

    def reap_expired_unconnected_sessions(self, *, now, grace_seconds: int) -> int:
        assert now is not None
        assert grace_seconds == 60
        return self.count


def _settings() -> Settings:
    return Settings(
        database_url=SecretStr("sqlite:///ignored"),
        api_base_url="https://api.test",
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
    )


def test_reaper_logs_zero_count_for_a_successful_empty_scan(caplog, monkeypatch) -> None:
    monkeypatch.setattr(logging.getLogger("app.worker"), "disabled", False)
    with caplog.at_level(logging.INFO, logger="app.worker"):
        assert run_reaper_once(_Store(0), _settings()) == 0
    assert "GATEWAY_BROWSER_SESSION_REAP count=0" in caplog.text
