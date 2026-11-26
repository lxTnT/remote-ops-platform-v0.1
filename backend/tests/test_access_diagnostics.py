from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from test_admin_access import GRANTS, GROUPS, ROOT, _grant, _group, _hospital, _login, _member

from app.core.config import get_settings
from app.db.models import (
    EnvironmentType,
    HospitalAccessGrant,
    LdapIdentityState,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    UserStatus,
    WorkspacePolicy,
    utcnow,
)


@pytest.fixture
def context(local_context, monkeypatch):
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    get_settings.cache_clear()
    client, session, admin = local_context
    _login(client)
    yield client, session, admin
    get_settings.cache_clear()


def _domain_user(session, login, *, self_enrolled=True, enabled=True):
    user = User(
        name="Shared name",
        role=UserRole.OPERATOR,
        status=UserStatus.ACTIVE if enabled else UserStatus.DISABLED,
    )
    session.add(user)
    session.flush()
    session.add(
        LdapIdentityState(
            user_id=user.id,
            directory_id=str(uuid4()),
            object_guid=uuid4(),
            login_name=login,
            self_enrolled_at=utcnow() if self_enrolled else None,
        )
    )
    session.commit()
    return str(user.id)


def _enable(session, hospital):
    session.add(
        RemoteEnvironment(
            hospital_id=UUID(hospital),
            name="Synthetic",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
    )
    session.commit()


def _users(client, **params):
    response = client.get(ROOT + "/access-users", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _diagnose(client, user, **params):
    response = client.get(f"{ROOT}/users/{user}/hospital-access-diagnostics", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_paginated_waiting_users_and_zero_direct_grant_group_onboarding(context):
    client, session, admin = context
    trainee = _domain_user(session, "same%a")
    peer = _domain_user(session, "same.b")
    manual = _domain_user(session, "manual", self_enrolled=False)
    _domain_user(session, "inactive", enabled=False)
    group = _group(client, "Response team")
    other_group = _group(client, "Night shift")
    assert client.get(GROUPS, params={"q": "sPon", "limit": 1}).json()["items"][0]["id"] == group
    assert client.get(GROUPS, params={"group_id": other_group}).json()["total"] == 1
    assert _users(client, q="%")["items"][0]["id"] == trainee
    assert _users(client, q="Shared name")["total"] == 4
    assert _users(client, q="Shared name", active_operators_only=True)["total"] == 3
    assert not _users(client, user_id=manual)["items"][0]["access_pending"]
    pages = [_users(client, pending_only=True, limit=1, offset=n) for n in (0, 1)]
    assert all(p["total"] == 2 for p in pages)
    assert {p["items"][0]["id"] for p in pages} == {trainee, peer}
    a = _hospital(session, "Alpha")
    b = _hospital(session, "Beta")
    c = _hospital(session, "Gamma")
    for hospital in (a, b, c):
        _enable(session, hospital)
    for hospital in (a, b):
        _grant(client, hospital, group_id=group)
    assert _diagnose(client, trainee)["access_pending"]
    assert client.put(_member(group, trainee)).json() == {"changed": True}
    assert client.put(_member(group, trainee)).json() == {"changed": False}
    assert _users(client, pending_only=True)["items"][0]["id"] == peer
    assert _users(client, pending_only=True)["total"] == 1
    actual = _diagnose(client, trainee, limit=1, offset=1)
    assert (actual["visible_total"], actual["total"], actual["access_pending"]) == (2, 2, False)
    assert actual["items"][0]["hospital_id"] == b
    assert actual["items"][0]["sources"][0]["group_name"] == "Response team"
    assert _diagnose(client, peer)["visible_total"] == 0
    _grant(client, c, group_id=group)
    assert _diagnose(client, trainee)["visible_total"] == 3
    assert (
        session.scalar(
            select(func.count())
            .select_from(HospitalAccessGrant)
            .where(HospitalAccessGrant.user_id == UUID(trainee))
        )
        == 0
    )
    assert _diagnose(client, admin.id)["global_admin"]
    member = client.get(f"{GROUPS}/{group}/members").json()["items"][0]
    assert (member["username"], member["auth_provider"]) == ("same%a", "LDAP")
    assert client.delete(_member(group, trainee)).json()["changed"]
    assert _diagnose(client, trainee)["access_pending"] is True


def test_diagnostics_distinguish_directory_state_from_grant_sources(context):
    client, session, _ = context
    uid = _domain_user(session, "domain.test")
    group = _group(client, "Team")
    client.put(_member(group, uid)).raise_for_status()
    no_env = _hospital(session, "No remote")
    disabled = _hospital(session, "Disabled", enabled=False)
    live = _hospital(session, "Live")
    future = _hospital(session, "Future")
    for hid in [disabled, live, future]:
        _enable(session, hid)
    _grant(client, no_env, user_id=uid)
    _grant(client, disabled, user_id=uid)
    expiry = (utcnow() - timedelta(hours=1)).isoformat() + "Z"
    start = (utcnow() + timedelta(hours=1)).isoformat() + "Z"
    _grant(client, future, user_id=uid, starts_at=start)
    _grant(client, future, group_id=group, expires_at=expiry)
    direct = _grant(client, live, user_id=uid)
    _grant(client, live, group_id=group)

    def rows():
        return {row["hospital_id"]: row for row in _diagnose(client, uid)["items"]}

    result = rows()
    assert result[no_env]["reason_codes"] == ["NO_ENABLED_ENVIRONMENT"]
    assert result[disabled]["reason_codes"] == ["HOSPITAL_DISABLED"]
    assert result[future]["reason_codes"] == ["NO_ACTIVE_GRANT"]
    assert {s["status"] for s in result[future]["sources"]} == {"NOT_STARTED", "EXPIRED"}
    assert result[live]["visible"] and len(result[live]["sources"]) == 2
    grant = client.get(GRANTS, params={"hospital_id": live, "user_id": uid}).json()["items"][0]
    assert (grant["principal_name"], grant["principal_username"], grant["principal_provider"]) == (
        "Shared name",
        "domain.test",
        "LDAP",
    )
    client.delete(f"{GRANTS}/{direct['id']}").raise_for_status()
    assert rows()[live]["sources"][0]["group_id"] == group and rows()[live]["visible"]
    client.patch(f"{GROUPS}/{group}", json={"enabled": False}).raise_for_status()
    group_rule = client.get(GRANTS, params={"hospital_id": live, "group_id": group}).json()[
        "items"
    ][0]
    assert not group_rule["effective_now"] and group_rule["hospital_ready"]
    future_rule = client.get(GRANTS, params={"hospital_id": future, "user_id": uid}).json()[
        "items"
    ][0]
    assert not future_rule["effective_now"] and future_rule["hospital_ready"]
    no_env_rule = client.get(GRANTS, params={"hospital_id": no_env, "user_id": uid}).json()[
        "items"
    ][0]
    assert no_env_rule["effective_now"] and not no_env_rule["hospital_ready"]
    assert rows()[live]["sources"][0]["status"] == "GROUP_DISABLED"
    assert (
        _diagnose(client, uid)["visible_total"] == 0
        and _users(client, pending_only=True)["total"] == 1
    )
