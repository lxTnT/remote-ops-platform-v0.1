import logging
import sys

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.logging import JsonFormatter, RedactQueryFilter
from app.main import create_app


def test_application_logs_drop_sensitive_request_and_error_data():
    def render(message, args=(), exc_info=None):
        record = logging.LogRecord("app", logging.ERROR, "safe", 1, message, args, exc_info)
        assert RedactQueryFilter().filter(record)
        return JsonFormatter().format(record)

    for example in (
        "GET /api/search?q=PRIVATE", "/guacamole/api/tokens/PRIVATE",
        "Authorization: Bearer PRIVATE", "token=PRIVATE", "Cookie: abc=PRIVATE",
    ):
        assert "PRIVATE" not in render(example)
        assert "PRIVATE" not in render("failed: %s", (example,))
    try:
        raise RuntimeError("PRIVATE")
    except RuntimeError:
        error = render("could not handle request", exc_info=sys.exc_info())
        assert "RuntimeError" in error and "PRIVATE" not in error
    assert "EVENT_REJECTED" in render("EVENT_REJECTED")


def test_controlled_runtime_excludes_fixture_even_with_legacy_flag(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "controlled")
    monkeypatch.setattr(settings, "p2_003e_acceptance_ui_enabled", True)
    with TestClient(create_app()) as client:
        assert client.get("/p2-003e/acceptance").status_code == 404
        assert client.get("/p2-003e/static/p2-003e-acceptance.js").status_code == 404
        assert client.post("/api/v1/p2-003e/acceptance/launch").status_code == 404
        assert client.get("/api/v1/auth/methods").status_code == 200
        assert client.get("/api/v1/hospitals?%71=PRIVATE").status_code == 422
        assert client.post("/api/v1/admin/file-transfer-audit/export?operator_name=PRIVATE").status_code == 422
        assert client.get("/api/v1/hospitals?limit=10").status_code == 401
        assert client.post("/api/v1/hospitals/search", json={"q": "PRIVATE"}).status_code == 401
