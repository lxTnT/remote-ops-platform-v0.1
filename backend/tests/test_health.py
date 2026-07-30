from importlib.metadata import version

from fastapi.testclient import TestClient

from app import __version__
from app.main import app

client = TestClient(app)


def test_health_returns_utc_service_status() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "remote-ops-api"
    assert payload["version"] == __version__
    assert app.version == __version__
    assert payload["timestamp"].endswith("Z")


def test_package_metadata_uses_application_version() -> None:
    assert version("remote-ops-platform-backend") == __version__


def test_not_found_uses_stable_error_envelope() -> None:
    response = client.get("/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "NOT_FOUND", "message": "Not Found", "details": None}
    }
