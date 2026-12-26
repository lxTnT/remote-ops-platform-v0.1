from typing import Annotated
from uuid import uuid4

import pytest
from fastapi import Depends, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_domain_auth import approve, local_login, login
from test_domain_auth import domain as domain

from app.api.auth import get_current_user
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.remote_environments import RemoteEnvironmentPatch
from app.api.security_audit import source_ip
from app.api.workspaces import LeaseAcquireRequest, LeaseRenewRequest, WorkspaceInstancePatch
from app.core.config import Settings, get_settings
from app.db.models import AuditLog, User


@pytest.mark.parametrize("bad", ["*", "192.0.2.0/24", "proxy", "fe80::1%eth0"])
def test_trust_is_one_explicit_ip(bad):
    with pytest.raises(ValidationError):
        Settings(trusted_proxy_ip=bad)


def test_only_trusted_peer_can_assert_one_canonical_source(monkeypatch):
    proxy = "192.0.2.100"
    monkeypatch.setenv("APP_TRUSTED_PROXY_IP", proxy)
    get_settings.cache_clear()

    def resolve(peer, *values):
        return source_ip(
            Request(
                {
                    "type": "http",
                    "client": (peer, 4444),
                    "headers": [(b"x-real-ip", value.encode()) for value in values]
                    + [(b"x-forwarded-for", b"192.0.2.88")],
                }
            )
        )

    try:
        assert resolve("192.0.2.4", "192.0.2.5") == "192.0.2.4"
        assert resolve(proxy, "::ffff:192.0.2.5") == "192.0.2.5"
        assert resolve(proxy, "2001:db8:0::9") == "2001:db8::9"
        for headers in [
            (),
            ("",),
            ("bad",),
            ("fe80::10%zone",),
            ("192.0.2.5, 192.0.2.6",),
            ("192.0.2.5", "192.0.2.6"),
        ]:
            assert resolve(proxy, *headers) == proxy
    finally:
        get_settings.cache_clear()


def test_two_sources_have_distinct_budgets_and_no_cleartext_identifiers(domain, monkeypatch):
    client, session, _, provider = domain
    provider.lookup_code = "NOT_FOUND"
    proxy = "192.0.2.100"
    monkeypatch.setenv("APP_TRUSTED_PROXY_IP", proxy)
    get_settings.cache_clear()
    with TestClient(client.app, client=(proxy, 3434)) as ingress:
        for index in range(32):
            response = ingress.post(
                "/api/v1/auth/ldap/login",
                headers={
                    "X-Real-IP": "192.0.2.1" if index < 31 else "192.0.2.2",
                    "X-Forwarded-For": f"192.0.2.{index + 4}",
                },
                json={"username": "example-login", "password": "private password"},
            )
            assert response.status_code == 401
    logs = session.scalars(select(AuditLog).where(AuditLog.action == "AUTH_LOGIN")).all()
    assert len(logs) == 32 and len(provider.calls) == 31
    assert [x.source_ip for x in logs if x.change_summary["reason"] == "source_limited"] == [
        "192.0.2.1"
    ]
    assert any(x.source_ip == "192.0.2.2" for x in logs)
    assert len({x.change_summary["login_ref"] for x in logs}) == 1
    for x in logs:
        assert x.actor_user_id is None
        assert "example-login" not in str(x.change_summary)
        assert "private password" not in str(x.change_summary)


def test_admin_denial_and_masked_hospital_keep_original_http_response(domain):
    client, session, _, provider = domain
    operator = approve(client, provider)
    assert login(client).status_code == 200
    assert client.get("/api/v1/users").status_code == 403
    hid = str(uuid4())
    assert client.get("/api/v1/hospitals/" + hid).status_code == 404
    events = session.scalars(
        select(AuditLog).where(AuditLog.action.in_(("ACCESS_DENIED", "ACCESS_UNAVAILABLE")))
    ).all()
    assert {(x.action, x.change_summary["reason"]) for x in events} == {
        ("ACCESS_DENIED", "FORBIDDEN"),
        ("ACCESS_UNAVAILABLE", "REMOTE_ENVIRONMENT_NOT_FOUND"),
    }
    assert all(str(x.actor_user_id) == operator and x.object_id is None for x in events)
    assert hid not in str([x.change_summary for x in events])


def test_denial_never_commits_rejected_changes(local_context):
    client, session, admin = local_context

    @client.app.post("/synthetic-deny")
    def deny(
        user: Annotated[User, Depends(get_current_user)], db: Annotated[Session, Depends(get_db)]
    ):
        user.name = "rejected update"
        db.flush()
        raise AppError("HOSPITAL_ACCESS_DENIED", "Unavailable", 404)

    local_login(client)
    assert client.post("/synthetic-deny").status_code == 404
    assert session.get(User, admin.id).name == admin.name
    row = session.scalars(select(AuditLog).where(AuditLog.action == "ACCESS_DENIED")).one()
    assert row.actor_user_id == admin.id
    assert row.change_summary == {"reason": "HOSPITAL_ACCESS_DENIED"}


def test_local_failures_are_correlated_without_supplying_a_username_to_audit(local_context):
    client, session, _ = local_context
    for name in ("example-login", "EXAMPLE-login", "other-user"):
        response = client.post(
            "/api/v1/auth/local/login", json={"username": name, "password": "example-secret"}
        )
        assert response.status_code == 401 and "login_ref" not in response.text
    logs = session.scalars(select(AuditLog).where(AuditLog.action == "AUTH_LOGIN")).all()
    assert len(logs) == 3 and len({x.change_summary["login_ref"] for x in logs}) == 2
    for x in logs:
        assert "example" not in str(x.change_summary)
        assert "other-user" not in str(x.change_summary)


def test_lease_control_characters_rejected_before_business_logic(local_context):
    client, _, _ = local_context
    local_login(client)
    path = f"/api/v1/remote-environments/{uuid4()}/leases"
    base = {
        "reason": "检修①\r\n第二步：复查。",
        "ticket_no": "工单-007",
        "idempotency_key": "request:1",
    }
    assert LeaseAcquireRequest(**base).reason == base["reason"]
    for field, bad in (
        ("reason", "\0"),
        ("reason", "\x85"),
        ("ticket_no", "\n"),
        ("ticket_no", "\u2028"),
        ("idempotency_key", "\t"),
    ):
        response = client.post(path, json={**base, field: bad + "secret sample"})
        assert response.status_code == 422 and "secret sample" not in response.text
        assert response.json()["error"]["details"][0]["loc"] == ["body", field]
    with pytest.raises(ValidationError):
        LeaseRenewRequest(idempotency_key="a\x7fb")
    with pytest.raises(ValidationError):
        WorkspaceInstancePatch(vm_name="a\nb")
    with pytest.raises(ValidationError):
        RemoteEnvironmentPatch(vpn_vendor="\t下游")
    assert RemoteEnvironmentPatch(instructions="一步\n二步").instructions == "一步\n二步"
