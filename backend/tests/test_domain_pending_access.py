from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from test_domain_auth import approve, local_login, login
from test_domain_auth import domain as domain

from app.auth.hospital_access import access_group_name_key
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    EnvironmentType,
    Hospital,
    HospitalAccessGrant,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    WorkspacePolicy,
    utcnow,
)


@pytest.fixture
def enrolled(domain, monkeypatch):
    client, session, _, _ = domain
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    monkeypatch.setenv("APP_LDAP_SELF_SERVICE_ENABLED", "true")
    get_settings.cache_clear()
    result = login(client)
    assert result.status_code == 200
    user_id = UUID(result.json()["user"]["id"])
    return client, session, user_id


def test_pending_session_reads_own_invitations_but_not_independent_access(enrolled):
    client, _, _ = enrolled
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.headers["Cache-Control"] == "no-store"
    assert me.json()["access_pending"] is True
    assert me.json()["auth_provider"] == "LDAP"
    assert set(me.json()) == {
        "id",
        "name",
        "role",
        "status",
        "auth_provider",
        "password_change_required",
        "access_pending",
    }

    missing_id = uuid4()
    assert client.get("/api/v1/me/collaborations/pending-count").json() == {"pending_count": 0}
    assert client.get("/api/v1/me/collaborations").json()["invitations"] == []
    protected_routes = (
        ("GET", "/api/v1/hospitals", None),
        ("GET", f"/api/v1/hospitals/{missing_id}", None),
        ("GET", "/api/v1/leases/mine", None),
        ("GET", f"/api/v1/leases/{missing_id}/collaboration/recipients?q=test", None),
        ("GET", "/api/v1/users", None),
        ("POST", f"/api/v1/leases/{missing_id}/launch", {}),
        (
            "POST",
            "/api/v1/auth/local/change-password",
            {"current_password": "unused", "new_password": "unused"},
        ),
    )
    for method, path, payload in protected_routes:
        result = client.request(method, path, json=payload)
        assert result.status_code == 403, (path, result.text)
        assert result.json()["error"]["code"] == "ACCESS_PENDING"
        assert not result.headers.get_list("Set-Cookie")

    assert client.post("/api/v1/auth/logout").json() == {"logged_out": True}
    assert client.get("/api/v1/auth/me").status_code == 401


def test_eligible_group_grant_unlocks_and_revocation_restricts_same_session(enrolled, monkeypatch):
    client, session, user_id = enrolled
    hospital = Hospital(
        external_hospital_id="synthetic-granted-hospital",
        feishu_record_id="synthetic-record",
        name="Granted hospital",
    )
    outside = Hospital(
        external_hospital_id="synthetic-outside-hospital",
        feishu_record_id="synthetic-outside-record",
        name="Out of scope hospital",
    )
    group = AccessGroup(name="Synthetic group", name_key=access_group_name_key("Synthetic group"))
    session.add_all([hospital, outside, group])
    session.flush()
    environment = RemoteEnvironment(
        hospital_id=hospital.id,
        name="Synthetic workspace",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.CONFIGURING,
    )
    outside_environment = RemoteEnvironment(
        hospital_id=outside.id,
        name="Out of scope workspace",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    grant = HospitalAccessGrant(group_id=group.id, hospital_id=hospital.id)
    session.add_all(
        [
            environment,
            outside_environment,
            grant,
            AccessGroupMember(group_id=group.id, user_id=user_id),
        ]
    )
    session.commit()
    assert client.get("/api/v1/auth/me").json()["access_pending"] is True

    environment.status = RemoteEnvironmentStatus.ENABLED
    session.commit()
    assert client.get("/api/v1/auth/me").json()["access_pending"] is False
    hospitals = client.get("/api/v1/hospitals").json()
    assert [row["id"] for row in hospitals["items"]] == [str(hospital.id)]
    assert client.get(f"/api/v1/hospitals/{outside.id}").status_code == 404

    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "false")
    get_settings.cache_clear()
    assert client.get("/api/v1/auth/me").json()["access_pending"] is True
    assert client.get("/api/v1/hospitals").json()["error"]["code"] == "ACCESS_PENDING"
    session.get(User, user_id).role = UserRole.ADMIN
    session.commit()
    assert client.get("/api/v1/auth/me").json()["access_pending"] is True
    assert client.get("/api/v1/users").json()["error"]["code"] == "ACCESS_PENDING"

    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    get_settings.cache_clear()
    assert client.get("/api/v1/auth/me").json()["access_pending"] is False
    assert client.get("/api/v1/users").status_code == 200

    session.get(User, user_id).role = UserRole.OPERATOR
    grant.expires_at = utcnow() - timedelta(seconds=1)
    session.commit()
    assert client.get("/api/v1/auth/me").json()["access_pending"] is True
    assert client.get("/api/v1/hospitals").json()["error"]["code"] == "ACCESS_PENDING"


def test_manual_domain_and_local_sessions_still_have_normal_entry_points(domain, monkeypatch):
    client, _, _, provider = domain
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    monkeypatch.setenv("APP_LDAP_SELF_SERVICE_ENABLED", "true")
    get_settings.cache_clear()
    approve(client, provider)
    response = login(client)
    assert response.status_code == 200
    assert response.json()["user"]["access_pending"] is False
    assert client.get("/api/v1/auth/me").json()["access_pending"] is False
    assert client.get("/api/v1/hospitals").status_code == 200

    local_login(client)
    assert client.get("/api/v1/auth/me").json()["access_pending"] is False
    assert client.get("/api/v1/users").status_code == 200
