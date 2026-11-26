from datetime import datetime, timedelta, timezone

from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.core.config import get_settings
from app.integration_observation import record

ROUTE = "/api/v1/admin/settings/integrations"


def test_public_observation_is_admin_only_and_older_records_do_not_replace_it(admin_context):
    factory, admin, operator = admin_context
    now = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
    expiry = now + timedelta(days=90)
    with factory.begin() as db:
        record(db, now, expiry)
    with factory.begin() as db:
        record(db, now - timedelta(days=1), expiry - timedelta(days=1))
    with _client(factory, admin=admin) as client:
        settings = get_settings().model_copy(update={"browser_transport_mode": "https"})
        client.app.dependency_overrides[get_settings] = lambda: settings
        response = client.get(ROUTE)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        summary = response.json()
        assert set(summary) == {"ldap", "pve", "feishu", "browser"}
        assert summary["browser"]["transport"] == "https"
        assert datetime.fromisoformat(summary["browser"]["certificate_expires_at"]) == expiry
        assert datetime.fromisoformat(summary["browser"]["certificate_observed_at"]) == now
        assert summary["pve"]["control_enabled"] is None
        assert "password" not in response.text and "token" not in response.text
        settings.browser_transport_mode = "http"
        assert client.get(ROUTE).json()["browser"]["certificate_expires_at"] is None
    with _client(factory, admin=None, operator=operator) as client:
        assert client.get(ROUTE).status_code == 403
    with _client(factory, admin=None) as client:
        assert client.get(ROUTE).status_code == 401
