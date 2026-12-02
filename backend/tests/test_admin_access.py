from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.api import access_diagnostics, admin_access
from app.auth.local import hash_password
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    HospitalAccessGrant,
    LocalCredential,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
    WorkspacePolicy,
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


def _enable_hospitals(session, *hospital_ids):
    session.add_all(
        RemoteEnvironment(
            hospital_id=UUID(hospital_id),
            name="Synthetic",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        for hospital_id in hospital_ids
    )
    session.commit()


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
        ("post", f"{GRANTS}/batch-preview", {"hospital_ids": [hospital], "user_id": actor}),
        (
            "post",
            f"{GRANTS}/batch",
            {"hospital_ids": [hospital], "user_id": actor, "expected_existing_grants": {}},
        ),
        ("get", f"{GROUPS}/{group}/join-preview?user_id={actor}", None),
        ("post", f"{GRANTS}/{grant}/change-preview", {"action": "REVOKE"}),
        (
            "post",
            f"{GRANTS}/{grant}/change",
            {"action": "REVOKE", "preview_token": "a" * 64},
        ),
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


@pytest.mark.parametrize("principal", ["user_id", "group_id"])
def test_batch_grants_preserve_existing_windows_and_audit_each_new_rule(
    local_context, monkeypatch, principal
):
    client, session, _admin = local_context
    _login(client)
    owner = _operator(session) if principal == "user_id" else _group(client, "Batch team")
    old = _hospital(session, "Already configured")
    live = _hospital(session, "Ready")
    pending = _hospital(session, "No remote environment")
    _enable_hospitals(session, old, live)
    monkeypatch.setattr(admin_access, "utcnow", lambda: datetime(2026, 11, 25, 9, 0))
    existing = _grant(client, old, **{principal: owner}, expires_at="2026-11-25T09:00:00Z")
    body = {
        principal: owner,
        "hospital_ids": [pending, old, live],
        "starts_at": "2026-11-25T17:00:00+08:00",
        "expires_at": "2026-12-01T09:00:00Z",
    }
    preview = client.post(f"{GRANTS}/batch-preview", json=body)
    assert preview.status_code == 200, preview.text
    assert preview.headers["cache-control"] == "no-store"
    rows = preview.json()["items"]
    assert [row["hospital_id"] for row in rows] == [pending, old, live]
    assert [row["disposition"] for row in rows] == ["CREATE", "EXISTS", "CREATE"]
    assert [row["grant_id"] for row in rows] == [None, existing["id"], None]
    assert [row["effective_now"] for row in rows] == [True, False, True]
    assert [row["hospital_ready"] for row in rows] == [False, True, True]
    assert rows[1]["starts_at"] is None
    assert rows[1]["expires_at"] == existing["expires_at"]
    assert len(session.scalars(select(HospitalAccessGrant)).all()) == 1

    saving_body = {**body, "expected_existing_grants": {old: existing["id"]}}
    saved = client.post(f"{GRANTS}/batch", json=saving_body)
    assert saved.status_code == 200, saved.text
    assert saved.headers["cache-control"] == "no-store"
    results = saved.json()["items"]
    assert results[1] == rows[1]
    for index in (0, 2):
        assert results[index]["grant_id"]
        assert results[index] == {
            **rows[index],
            "disposition": "CREATED",
            "grant_id": results[index]["grant_id"],
        }
        assert results[index]["starts_at"] == "2026-11-25T09:00:00Z"

    # A lost response or retry with newly entered dates must preserve every original window.
    repeated = client.post(
        f"{GRANTS}/batch", json={**saving_body, "starts_at": None, "expires_at": None}
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["items"] == [{**row, "disposition": "EXISTS"} for row in results]
    assert len(session.scalars(select(HospitalAccessGrant)).all()) == 3
    audits = session.scalars(
        select(AuditLog).where(AuditLog.action == "HOSPITAL_ACCESS_GRANT_CREATED")
    ).all()
    assert {str(audit.object_id) for audit in audits} == {row["grant_id"] for row in results}
    assert len(audits) == 3
    new_audit = next(audit for audit in audits if str(audit.object_id) == results[0]["grant_id"])
    assert new_audit.change_summary == {
        "hospital_id": pending,
        "user_id": owner if principal == "user_id" else None,
        "group_id": owner if principal == "group_id" else None,
        "starts_at": "2026-11-25T09:00:00Z",
        "expires_at": "2026-12-01T09:00:00Z",
    }


def test_batch_grant_validation_and_failed_audit_leave_no_partial_grants(
    local_context, monkeypatch
):
    client, session, _admin = local_context
    _login(client)
    user = _operator(session)
    first = _hospital(session, "First")
    second = _hospital(session, "Second")
    unsynced = _hospital(session, "Unsynced", synced=False)
    body = {"user_id": user, "hospital_ids": [first, second]}
    assert client.post(f"{GRANTS}/batch", json=body).status_code == 422
    saving_body = {**body, "expected_existing_grants": {}}
    for invalid in ({unsynced: str(uuid4())}, {first: ""}, {first: None}, None):
        invalid_body = {**saving_body, "expected_existing_grants": invalid}
        assert client.post(f"{GRANTS}/batch", json=invalid_body).status_code == 422
    for endpoint in ("batch-preview", "batch"):
        request_body = body if endpoint == "batch-preview" else saving_body
        for overrides, status in [
            ({"hospital_ids": []}, 422),
            ({"hospital_ids": [first, first]}, 422),
            ({"hospital_ids": [str(uuid4()) for _ in range(101)]}, 422),
            ({"user_id": None}, 422),
            ({"group_id": str(uuid4())}, 422),
            ({"starts_at": "2026-11-25T09:00:00"}, 422),
            (
                {"starts_at": "2026-11-25T09:00:00Z", "expires_at": "2026-11-25T17:00:00+08:00"},
                422,
            ),
            ({"hospital_ids": [first, unsynced]}, 404),
            ({"hospital_ids": [first, str(uuid4())]}, 404),
        ]:
            response = client.post(f"{GRANTS}/{endpoint}", json={**request_body, **overrides})
            assert response.status_code == status, response.text
            if status == 404:
                assert response.json()["error"]["code"] == "HOSPITAL_NOT_FOUND"
    assert session.scalars(select(HospitalAccessGrant)).all() == []

    # Fail after the grant rows and one audit have been staged.
    record_change = admin_access._record_change
    calls = 0

    def fail_second_audit(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("Synthetic audit write failure")
        record_change(*args)

    monkeypatch.setattr(admin_access, "_record_change", fail_second_audit)
    with pytest.raises(RuntimeError, match="Synthetic audit write failure"):
        client.post(f"{GRANTS}/batch", json=saving_body)
    assert calls == 2
    assert session.scalars(select(HospitalAccessGrant)).all() == []
    assert not session.scalars(
        select(AuditLog).where(AuditLog.action == "HOSPITAL_ACCESS_GRANT_CREATED")
    ).all()


@pytest.mark.parametrize("replace_existing", [False, True])
def test_batch_save_rejects_preview_of_revoked_or_replaced_grant(local_context, replace_existing):
    client, session, _admin = local_context
    _login(client)
    user = _operator(session)
    already_granted = _hospital(session, "Existing")
    selected_for_create = _hospital(session, "New")
    existing = _grant(client, already_granted, user_id=user)
    preview_body = {"user_id": user, "hospital_ids": [already_granted, selected_for_create]}
    preview = client.post(f"{GRANTS}/batch-preview", json=preview_body)
    assert preview.status_code == 200, preview.text
    rows = preview.json()["items"]
    assert [row["disposition"] for row in rows] == ["EXISTS", "CREATE"]
    expected = {
        row["hospital_id"]: row["grant_id"] for row in rows if row["disposition"] == "EXISTS"
    }
    client.delete(f"{GRANTS}/{existing['id']}").raise_for_status()
    replacement = (
        _grant(client, already_granted, user_id=user, expires_at="2026-12-01T09:00:00Z")
        if replace_existing
        else None
    )
    grant_ids_before = [str(grant.id) for grant in session.scalars(select(HospitalAccessGrant))]
    if replacement is not None:
        assert grant_ids_before == [replacement["id"]]
        assert replacement["id"] != existing["id"]
    else:
        assert grant_ids_before == []
    audits_before = session.scalars(select(AuditLog.id)).all()

    saved = client.post(
        f"{GRANTS}/batch", json={**preview_body, "expected_existing_grants": expected}
    )
    assert saved.status_code == 409, saved.text
    assert saved.json()["error"]["code"] == "HOSPITAL_ACCESS_BATCH_PREVIEW_STALE"
    assert [
        str(grant.id) for grant in session.scalars(select(HospitalAccessGrant))
    ] == grant_ids_before
    assert set(session.scalars(select(AuditLog.id))) == set(audits_before)


def test_group_join_preview_matches_directory_and_never_counts_overlapping_sources(
    local_context, monkeypatch
):
    client, session, _admin = local_context
    monkeypatch.setattr(admin_access.get_settings(), "hospital_access_enforced", True)
    now = datetime(2026, 11, 25, 9, 0)
    monkeypatch.setattr(admin_access, "utcnow", lambda: now)
    monkeypatch.setattr(access_diagnostics, "utcnow", lambda: now)
    _login(client)
    user = _operator(session)
    direct = _hospital(session, "Direct access")
    inherited = _hospital(session, "Inherited access")
    added = _hospital(session, "New access")
    pending = _hospital(session, "No remote environment")
    future = _hospital(session, "Future grant")
    expired = _hospital(session, "Expired grant")
    _enable_hospitals(session, direct, inherited, added, future, expired)
    old = _group(client, "Existing team")
    new = _group(client, "New team")
    client.put(_member(old, user)).raise_for_status()
    _grant(client, direct, user_id=user)
    _grant(client, inherited, group_id=old)
    for hospital in (direct, inherited, added, pending):
        _grant(client, hospital, group_id=new)
    _grant(client, future, group_id=new, starts_at="2026-11-26T09:00:00Z")
    _grant(client, expired, group_id=new, expires_at="2026-11-25T09:00:00Z")

    path = f"{GROUPS}/{new}/join-preview"
    expected = {
        "group_enabled": True,
        "already_member": False,
        "current_visible_total": 2,
        "projected_visible_total": 3,
        "added_visible_total": 1,
        "configured_hospital_total": 6,
    }
    result = client.get(path, params={"user_id": user})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    assert result.json() == expected
    assert client.get(f"{GROUPS}/{new}/members").json()["items"] == []

    client.patch(f"{GROUPS}/{new}", json={"enabled": False}).raise_for_status()
    assert client.get(path, params={"user_id": user}).json() == {
        **expected,
        "group_enabled": False,
        "projected_visible_total": 2,
        "added_visible_total": 0,
    }
    client.patch(f"{GROUPS}/{new}", json={"enabled": True}).raise_for_status()
    client.put(_member(new, user)).raise_for_status()
    diagnosis = client.get(f"{ROOT}/users/{user}/hospital-access-diagnostics").json()
    assert diagnosis["visible_total"] == expected["projected_visible_total"]
    assert client.get(path, params={"user_id": user}).json() == {
        **expected,
        "already_member": True,
        "current_visible_total": 3,
        "added_visible_total": 0,
    }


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
