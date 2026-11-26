from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import select

from app.api import admin_access
from app.auth.local import hash_password
from app.db.models import (
    AuditLog,
    Hospital,
    LocalCredential,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
)

ROOT = "/api/v1/admin"
GROUPS = f"{ROOT}/access-groups"
GRANTS = f"{ROOT}/hospital-grants"
PASSWORD = "Admin-Password-123!"


def _login(client, username="admin", password=PASSWORD):
    response = client.post(
        "/api/v1/auth/local/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text


def _operator(session, *, status=UserStatus.ACTIVE, with_login=False):
    user = User(name=f"Fixture {uuid4()}", role=UserRole.OPERATOR, status=status)
    session.add(user)
    session.flush()
    if with_login:
        session.add(
            UserIdentity(
                user_id=user.id, provider=UserIdentityProvider.LOCAL, external_id="operator"
            )
        )
        session.add(
            LocalCredential(
                user_id=user.id,
                username="operator",
                password_hash=hash_password(PASSWORD),
                password_must_change=False,
            )
        )
    session.commit()
    return str(user.id)


def _hospital(session, name, *, synced=True, enabled=True):
    key = str(uuid4())
    hospital = Hospital(
        name=name,
        external_hospital_id=key,
        feishu_record_id=f"fixture-{key}" if synced else None,
        enabled=enabled,
    )
    session.add(hospital)
    session.commit()
    return str(hospital.id)


def _group(client, name, **fields):
    response = client.post(GROUPS, json={"name": name, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _member(group_id, user_id):
    return f"{GROUPS}/{group_id}/members/{user_id}"


def _grant(client, hospital_id, **fields):
    response = client.post(GRANTS, json={"hospital_id": hospital_id, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def _preview(client, user_id, **query):
    response = client.get(f"{ROOT}/users/{user_id}/hospital-access-preview", params=query)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_access_configuration_requires_admin_on_all_read_and_write_paths(local_context):
    client, session, admin = local_context
    actor = _operator(session, with_login=True)
    hospital = _hospital(session, "Synthetic")
    group = str(uuid4())
    grant = str(uuid4())
    requests = [
        ("get", GROUPS, None),
        ("post", GROUPS, {"name": "Not permitted"}),
        ("patch", f"{GROUPS}/{group}", {"enabled": False}),
        ("get", f"{GROUPS}/{group}/members", None),
        ("put", _member(group, actor), None),
        ("delete", _member(group, actor), None),
        ("get", GRANTS, None),
        ("post", GRANTS, {"hospital_id": hospital, "user_id": actor}),
        ("delete", f"{GRANTS}/{grant}", None),
        ("get", f"{ROOT}/users/{admin.id}/hospital-access-preview", None),
        ("get", f"{ROOT}/access-users", None),
        ("get", f"{ROOT}/users/{admin.id}/hospital-access-diagnostics", None),
    ]
    for expected in (401, 403):
        if expected == 403:
            _login(client, "operator")
        for method, path, body in requests:
            response = client.request(method, path, **({"json": body} if body else {}))
            assert response.status_code == expected, (method, path, response.text)
            assert response.headers["cache-control"] == "no-store"


def test_group_and_membership_configuration_is_audited_and_idempotent(local_context):
    client, session, admin = local_context
    user = _operator(session)
    inactive = _operator(session, status=UserStatus.DISABLED)
    _login(client)
    group = _group(client, "  Team A  ", description="  First team  ")
    other = _group(client, "Team B")
    duplicate = client.post(GROUPS, json={"name": "team Ａ"})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "ACCESS_GROUP_NAME_CONFLICT"
    assert client.patch(f"{GROUPS}/{other}", json={"name": "Team A"}).status_code == 409
    assert client.patch(f"{GROUPS}/{other}", json={"name": None}).status_code == 422
    assert client.patch(f"{GROUPS}/{other}", json={"enabled": None}).status_code == 422
    assert client.post(GROUPS, json={"name": "\u3000"}).status_code == 422

    path = _member(group, user)
    assert client.put(path).json() == {"changed": True}
    assert client.put(path).json() == {"changed": False}
    assert client.put(_member(group, inactive)).status_code == 422
    assert client.put(_member(group, str(admin.id))).status_code == 422
    response = client.get(f"{GROUPS}/{group}/members")
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["total"] == 1
    assert set(response.json()["items"][0]) == {
        "id",
        "name",
        "role",
        "status",
        "username",
        "auth_provider",
    }
    assert response.json()["items"][0]["id"] == user

    changed = client.patch(f"{GROUPS}/{group}", json={"description": None, "enabled": False})
    assert changed.json() == {
        "id": group,
        "name": "Team A",
        "description": None,
        "enabled": False,
        "member_count": 1,
    }
    assert client.get(GROUPS, params={"offset": 1, "limit": 1}).json() == {
        "items": [
            {
                "id": other,
                "name": "Team B",
                "description": None,
                "enabled": True,
                "member_count": 0,
            }
        ],
        "total": 2,
        "offset": 1,
        "limit": 1,
        "enforced": False,
    }
    assert client.get(GROUPS, params={"limit": 101}).status_code == 422
    assert client.delete(path).json() == {"changed": True}
    assert client.delete(path).json() == {"changed": False}
    logs = client.get(f"{ROOT}/audit-logs", params={"category": "OPERATION"}).json()["items"]
    assert {row["action"] for row in logs} == {
        "ACCESS_GROUP_CREATED",
        "ACCESS_GROUP_UPDATED",
        "ACCESS_GROUP_MEMBER_ADDED",
        "ACCESS_GROUP_MEMBER_REMOVED",
    }
    assert len(logs) == 5
    updated = next(row for row in logs if row["action"] == "ACCESS_GROUP_UPDATED")
    assert updated["access_change"]["group_id"] == group
    assert updated["access_change"]["enabled_before"] is True
    assert updated["access_change"]["enabled_after"] is False
    assert updated["detail_fields"] == ["description", "enabled"]
    added = next(row for row in logs if row["action"] == "ACCESS_GROUP_MEMBER_ADDED")
    assert added["access_change"]["group_id"] == group
    assert added["access_change"]["user_id"] == user
    membership_logs = session.scalars(
        select(AuditLog).where(
            AuditLog.action.in_(("ACCESS_GROUP_MEMBER_ADDED", "ACCESS_GROUP_MEMBER_REMOVED"))
        )
    ).all()
    assert len(membership_logs) == 2
    assert all(row.change_summary == {"user_id": user} for row in membership_logs)


def test_grant_preview_unions_current_sources_and_preserves_explicit_removals(
    local_context, monkeypatch
):
    client, session, admin = local_context
    user = _operator(session)
    first = _hospital(session, "01")
    second = _hospital(session, "02", enabled=False)
    dormant = _hospital(session, "03")
    monkeypatch.setattr(admin_access, "utcnow", lambda: datetime(2026, 11, 25, 9, 0))
    _login(client)
    group = _group(client, "Team A")
    other = _group(client, "Team B")
    assert client.put(_member(group, user)).status_code == 200
    assert client.put(_member(other, user)).status_code == 200
    direct = _grant(
        client,
        first,
        user_id=user,
        starts_at="2026-11-24T09:00:00Z",
        expires_at="2026-12-01T09:00:00Z",
    )
    _grant(client, first, group_id=group, starts_at="2026-11-25T17:00:00+08:00")
    _grant(client, first, group_id=other)
    _grant(client, second, group_id=group)
    _grant(client, dormant, group_id=group, expires_at="2026-11-25T09:00:00Z")
    _grant(client, dormant, user_id=user, starts_at="2026-11-26T09:00:00Z")
    assert client.patch(f"{GROUPS}/{other}", json={"enabled": False}).status_code == 200

    first_page = _preview(client, user, limit=1)
    assert first_page["total"] == 2
    assert first_page["items"] == [
        {
            "hospital_id": first,
            "hospital_name": "01",
            "hospital_enabled": True,
            "direct": True,
            "groups": [{"id": group, "name": "Team A"}],
        }
    ]
    next_page = _preview(client, user, limit=1, offset=1)
    assert next_page["total"] == 2
    assert next_page["items"][0]["hospital_id"] == second
    assert next_page["items"][0]["hospital_enabled"] is False
    assert next_page["items"][0]["direct"] is False
    assert _preview(client, str(admin.id))["global_admin"] is True

    by_group = client.get(GRANTS, params={"group_id": group, "hospital_id": first})
    assert by_group.headers["cache-control"] == "no-store"
    assert by_group.json()["total"] == 1
    assert by_group.json()["items"][0]["starts_at"] == "2026-11-25T09:00:00Z"
    revoke = f"{GRANTS}/{direct['id']}"
    assert client.delete(revoke).json() == {"changed": True}
    assert client.delete(revoke).json() == {"changed": False}
    assert _preview(client, user)["items"][0]["direct"] is False
    assert client.delete(_member(group, user)).json() == {"changed": True}
    assert _preview(client, user)["items"] == []

    target = session.get(User, user)
    target.status = UserStatus.DISABLED
    session.commit()
    assert _preview(client, user)["total"] == 0
    logs = client.get(
        f"{ROOT}/audit-logs", params={"category": "OPERATION", "object_id": direct["id"]}
    ).json()["items"]
    assert {row["action"] for row in logs} == {
        "HOSPITAL_ACCESS_GRANT_CREATED",
        "HOSPITAL_ACCESS_GRANT_REVOKED",
    }
    for row in logs:
        assert row["access_change"] == {
            "user_id": user,
            "group_id": None,
            "hospital_id": first,
            "enabled_before": None,
            "enabled_after": None,
            "starts_at": "2026-11-24T09:00:00Z",
            "expires_at": "2026-12-01T09:00:00Z",
        }


def test_grants_require_canonical_hospital_one_principal_and_valid_window(local_context):
    client, session, _admin = local_context
    user = _operator(session)
    synced = _hospital(session, "Synced")
    unsynced = _hospital(session, "Unsynced", synced=False)
    _login(client)
    group = _group(client, "Team")
    base = {"hospital_id": synced}
    cases = [
        (base, 422),
        ({**base, "user_id": user, "group_id": group}, 422),
        ({**base, "user_id": user, "starts_at": "2026-11-25T09:00:00"}, 422),
        (
            {
                **base,
                "user_id": user,
                "starts_at": "2026-11-26T09:00:00Z",
                "expires_at": "2026-11-25T09:00:00Z",
            },
            422,
        ),
        ({"hospital_id": unsynced, "group_id": group}, 404),
        ({**base, "user_id": str(uuid4())}, 404),
        ({**base, "group_id": str(uuid4())}, 404),
    ]
    for payload, expected in cases:
        response = client.post(GRANTS, json=payload)
        assert response.status_code == expected, response.text

    _grant(client, synced, user_id=user)
    duplicate = client.post(GRANTS, json={**base, "user_id": user})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "HOSPITAL_ACCESS_GRANT_CONFLICT"
    assert client.get(GRANTS).json()["total"] == 1


def test_access_audit_projection_validates_types_and_never_returns_raw_summary(local_context):
    client, session, admin = local_context
    user = _operator(session)
    hospital = _hospital(session, "Synthetic")
    _login(client)
    group_id = _group(client, "Team A")
    sentinel = "secret-should-not-leave-audit-storage"
    session.add_all(
        [
            AuditLog(
                actor_user_id=admin.id,
                action="HOSPITAL_ACCESS_GRANT_REVOKED",
                object_type="HOSPITAL_ACCESS_GRANT",
                object_id=uuid4(),
                result="SUCCESS",
                change_summary={
                    "hospital_id": hospital,
                    "user_id": user,
                    "group_id": {"secret": sentinel},
                    "starts_at": sentinel,
                    "expires_at": "2026-12-01T19:00:00.123456Z",
                    "enabled_after": True,
                    "binding_password": sentinel,
                },
            ),
            AuditLog(
                actor_user_id=admin.id,
                action="ACCESS_GROUP_UPDATED",
                object_type="ACCESS_GROUP",
                object_id=UUID(group_id),
                result="SUCCESS",
                change_summary={
                    "fields": ["name", sentinel],
                    "enabled_before": 1,
                    "enabled_after": False,
                    "user_id": user,
                },
            ),
            AuditLog(
                actor_user_id=admin.id,
                action="ACCESS_GROUP_MEMBER_ADDED",
                object_type="USER",
                object_id=UUID(user),
                result="SUCCESS",
                change_summary={"user_id": user, "unknown": sentinel},
            ),
        ]
    )
    session.commit()
    response = client.get(f"{ROOT}/audit-logs", params={"category": "OPERATION"})
    assert response.status_code == 200
    assert sentinel not in response.text
    logs = {row["action"]: row for row in response.json()["items"]}
    revoked = logs["HOSPITAL_ACCESS_GRANT_REVOKED"]["access_change"]
    assert revoked == {
        "user_id": user,
        "group_id": None,
        "hospital_id": hospital,
        "enabled_before": None,
        "enabled_after": None,
        "starts_at": None,
        "expires_at": "2026-12-01T19:00:00.123456Z",
    }
    updated = logs["ACCESS_GROUP_UPDATED"]
    assert updated["detail_fields"] == ["name"]
    assert updated["access_change"]["enabled_before"] is None
    assert updated["access_change"]["enabled_after"] is None
    assert updated["access_change"]["user_id"] is None
    assert logs["ACCESS_GROUP_MEMBER_ADDED"]["access_change"] is None
