from __future__ import annotations

from sqlalchemy import event, select, text

from app.db.models import AuthSession, ProxmoxRefreshControl, User, UserRole, UserStatus

URL = "/api/v1/admin/proxmox-refresh/status"


def login(client):
    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "Admin-Password-123!"},
        ).status_code
        == 200
    )


def setup(session):
    session.add(ProxmoxRefreshControl(id=1, enabled=False))
    session.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
    session.execute(text("INSERT INTO alembic_version VALUES ('20261016_0025')"))
    session.commit()


def test_admin_get_is_read_only_and_public_dto(local_context):
    client, session, _ = local_context
    setup(session)
    login(client)
    statements = []

    def handler(_c, _cu, sql, _p, _ct, _m):
        statements.append(sql)

    event.listen(session.get_bind(), "before_cursor_execute", handler)
    try:
        response = client.get(URL)
    finally:
        event.remove(session.get_bind(), "before_cursor_execute", handler)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["state"] == "STOPPED"
    assert response.json()["server_time"].endswith("Z")
    assert response.json()["capability_reported"] is None
    assert all(sql.lstrip().upper().startswith("SELECT") for sql in statements)
    assert not any("FOR UPDATE" in sql for sql in statements)
    assert sum("runtime_report" in sql for sql in statements) == 1
    assert client.post(URL).status_code == 405


def test_unauthenticated_and_regular_user_no_store_no_query(local_context, monkeypatch):
    import app.api.proxmox_refresh as route

    client, session, admin = local_context
    calls = []
    monkeypatch.setattr(route, "read_status", lambda *_a: calls.append(True))
    response = client.get(URL)
    assert response.status_code == 401 and response.headers["cache-control"] == "no-store"
    login(client)
    session.get(User, admin.id).role = UserRole.OPERATOR
    session.commit()
    response = client.get(URL)
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
    assert calls == []


def test_disabled_auth_revocation_is_only_write(local_context):
    client, session, admin = local_context
    setup(session)
    login(client)
    session.get(User, admin.id).status = UserStatus.DISABLED
    session.commit()
    statements = []

    def handler(_c, _cu, sql, _p, _ct, _m):
        statements.append(sql)

    event.listen(session.get_bind(), "before_cursor_execute", handler)
    try:
        response = client.get(URL)
    finally:
        event.remove(session.get_bind(), "before_cursor_execute", handler)
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
    writes = [
        sql for sql in statements if sql.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE"))
    ]
    assert len(writes) == 1 and "auth_sessions" in writes[0] and "revoked_at" in writes[0]
    assert session.scalar(select(AuthSession.revoked_at)) is not None
    control = session.get(ProxmoxRefreshControl, 1)
    assert control.enabled is False and control.runtime_report is None


def test_missing_control_schema_and_head_fail_503_no_store(local_context):
    client, session, _ = local_context
    login(client)
    response = client.get(URL)
    assert response.status_code == 503 and response.headers["cache-control"] == "no-store"
    assert response.json()["error"]["code"] == "PVE_REFRESH_STATE_UNAVAILABLE"
    assert "SELECT" not in response.text
    setup(session)
    session.execute(text("UPDATE alembic_version SET version_num='20260913_0023'"))
    session.commit()
    assert client.get(URL).status_code == 503


def test_password_change_required_does_not_query_status(local_context, monkeypatch):
    import app.api.proxmox_refresh as route

    client, session, admin = local_context
    login(client)
    session.get(User, admin.id).local_credentials.password_must_change = True
    session.commit()
    calls = []
    monkeypatch.setattr(route, "read_status", lambda *_a: calls.append(True))
    response = client.get(URL)
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
    assert calls == []
