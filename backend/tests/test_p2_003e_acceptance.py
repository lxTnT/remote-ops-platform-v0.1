from __future__ import annotations

from app.core.config import get_settings


def test_acceptance_page_is_disabled_by_default(local_context) -> None:
    client, _session, _admin = local_context
    assert client.post(
        "/api/v1/auth/local/login",
        json={"username": "admin", "password": "Admin-Password-123!"},
    ).status_code == 200
    response = client.get("/p2-003e/acceptance")
    assert response.status_code == 404


def test_acceptance_page_exposes_only_the_controlled_same_origin_flow(
    monkeypatch, local_context
) -> None:
    monkeypatch.setenv("APP_P2_003E_ACCEPTANCE_UI_ENABLED", "true")
    get_settings.cache_clear()
    client, _session, _admin = local_context
    response = client.get("/p2-003e/acceptance")
    assert response.status_code == 200
    assert "launch_reference" in response.text
    assert "/v1/browser/redeem" in response.text
    assert 'type="password"' in response.text
    assert "window.location.assign('/v1/browser/handoff')" in response.text
    assert "window.location.origin" in response.text
    assert "location.assign('/guacamole/" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "form-action 'self'" in response.headers["content-security-policy"]
    get_settings.cache_clear()
