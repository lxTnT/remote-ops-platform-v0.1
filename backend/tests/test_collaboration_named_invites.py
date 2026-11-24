"""Named collaboration invitations through the real API and session checks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from test_workspace_collaboration import GatewayFixture
from test_workspace_leases import _seed
from test_workspace_leases import workspace_db as _workspace_db_fixture

from app.api.auth import _hash_secret
from app.api.collaboration import _gateway
from app.api.dependencies import get_db
from app.core.config import get_settings
from app.db.models import (
    AuthSession,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    LdapIdentityState,
    LocalCredential,
    RemoteSession,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.main import create_app
from app.workspaces.service import acquire_lease, mark_in_use

workspace_db = _workspace_db_fixture


def _headers(actor, *, key=None):
    headers = {"Cookie": f"platform_session=named-fixture-{actor}"}
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


@pytest.fixture
def named_case(workspace_db, monkeypatch):
    directory_id = str(uuid4())
    settings = get_settings()
    monkeypatch.setattr(settings, "collaboration_enabled", True)
    monkeypatch.setattr(settings, "browser_transport_mode", "https")
    monkeypatch.setattr(settings, "ldap_enabled", True)
    monkeypatch.setattr(settings, "ldap_directory_id", directory_id)
    monkeypatch.setattr(
        "app.auth.domain_sessions.directory_for",
        lambda *_args: pytest.fail("Recipient search must never query the directory"),
    )
    owner, admin, environment, instance, _ = _seed(workspace_db)
    ids = {"owner": owner.id, "admin": admin.id}

    with workspace_db() as session:
        session.get(User, owner.id).name = "Pilot Help Owner"
        session.get(User, admin.id).name = "Pilot Help Admin"
        for label, name, username, status, reset in (
            ("guest", "Pilot Help Peer", "named-peer-one", UserStatus.ACTIVE, False),
            ("other", "Pilot Help Peer", "named-peer-two", UserStatus.ACTIVE, False),
            ("inactive", "Pilot Help Inactive", "named-inactive", UserStatus.DISABLED, False),
            ("reset", "Pilot Help Reset", "named-reset", UserStatus.ACTIVE, True),
            ("domain", "Pilot Help Directory", None, UserStatus.ACTIVE, False),
        ):
            user = User(name=name, role=UserRole.OPERATOR, status=status)
            session.add(user)
            session.flush()
            ids[label] = user.id
            if username:
                session.add(
                    LocalCredential(
                        user_id=user.id,
                        username=username,
                        password_hash="unused",
                        password_must_change=reset,
                    )
                )
        object_guid = uuid4()
        session.add_all(
            [
                LdapIdentityState(
                    user_id=ids["domain"],
                    directory_id=directory_id,
                    object_guid=object_guid,
                    login_name="domain-helper@directory.invalid",
                ),
                UserIdentity(
                    user_id=ids["domain"],
                    provider=UserIdentityProvider.LDAP,
                    external_id=f"{directory_id}:{object_guid}",
                ),
                *[User(name=f"Bulk Match {index:02d}") for index in range(15)],
            ]
        )
        for label in ("owner", "admin", "guest", "guest-alt", "other"):
            session.add(
                AuthSession(
                    user_id=ids["guest" if label == "guest-alt" else label],
                    token_hash=_hash_secret(f"named-fixture-{label}"),
                    provider=UserIdentityProvider.LOCAL,
                    expires_at=utcnow() + timedelta(minutes=10),
                )
            )
        lease = acquire_lease(
            session,
            environment_id=environment.id,
            user_id=owner.id,
            reason="Named collaboration fixture",
            idempotency_key="named-collaboration-lease",
        )
        session.get(WorkspaceInstance, instance.id).collaboration_enabled = True
        mark_in_use(session, lease.id, actor_user_id=owner.id)
        launch_reference = "named-fixture-launch"
        session.add_all(
            [
                RemoteSession(
                    lease_id=lease.id,
                    guacamole_session_id=str(uuid4()),
                    connection_id=instance.guacamole_connection_id,
                    launch_reference=launch_reference,
                    connect_event_id=uuid4(),
                    ticket_digest="a" * 64,
                    browser_session_digest="b" * 64,
                ),
                GuacamoleLaunchIntent(
                    lease_id=lease.id,
                    connection_id=instance.guacamole_connection_id,
                    launch_reference=launch_reference,
                    expires_at=utcnow() + timedelta(seconds=45),
                    idempotency_key_hash="c" * 64,
                    request_fingerprint="d" * 64,
                    status=GuacamoleLaunchIntentStatus.CONNECTED,
                    collaboration_tracking=True,
                ),
            ]
        )
        session.commit()
        lease_id = lease.id

    app = create_app()
    gateway = GatewayFixture()

    def override_db():
        with workspace_db() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[_gateway] = lambda: gateway
    prefix = f"/api/v1/leases/{lease_id}/collaboration"
    with TestClient(app, base_url="https://testserver") as client:
        yield SimpleNamespace(
            app=app,
            client=client,
            gateway=gateway,
            ids=ids,
            prefix=prefix,
            workspace_db=workspace_db,
        )


def _find(case, query, actor="owner"):
    return case.client.get(
        f"{case.prefix}/recipients", params={"q": query}, headers=_headers(actor)
    )


def _invite(case, recipient, *, key="named-invite"):
    return case.client.post(
        f"{case.prefix}/invitations",
        headers=_headers("owner", key=key),
        json={"recipient_user_id": str(recipient)},
    )


def _overview(case, actor):
    return case.client.get("/api/v1/me/collaborations", headers=_headers(actor)).json()


def _pending(case, actor):
    return case.client.get("/api/v1/me/collaborations/pending-count", headers=_headers(actor))


def test_search_only_exposes_bounded_eligible_account_choices(named_case):
    result = _find(named_case, " pilot help ")
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    choices = result.json()["recipients"]
    assert {item["user_id"] for item in choices} == {
        str(named_case.ids[label]) for label in ("guest", "other", "domain")
    }
    assert all(set(item) == {"user_id", "display_name", "account_hint"} for item in choices)
    assert (
        len({item["account_hint"] for item in choices if item["display_name"] == "Pilot Help Peer"})
        == 2
    )
    assert [_["user_id"] for _ in _find(named_case, "named-peer-one").json()["recipients"]] == [
        str(named_case.ids["guest"])
    ]
    domain = _find(named_case, "domain-helper").json()["recipients"]
    assert [item["user_id"] for item in domain] == [str(named_case.ids["domain"])]
    assert "directory.invalid" not in domain[0]["account_hint"]
    assert len(_find(named_case, "Bulk Match").json()["recipients"]) == 10
    assert _find(named_case, "%_").json()["recipients"] == []
    assert _find(named_case, "   ").status_code == 422
    assert _find(named_case, "Pilot Help", actor="other").status_code == 404
    assert _find(named_case, "Pilot Help", actor="admin").status_code == 403


@pytest.mark.parametrize("label", ["owner", "admin", "inactive", "reset", "missing"])
def test_direct_invite_rejects_ineligible_accounts(named_case, label):
    rejected = _invite(named_case, named_case.ids.get(label, uuid4()))
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "COLLABORATION_RECIPIENT_INVALID"
    assert named_case.gateway.operations == []


def test_direct_invitation_reuses_account_accept_and_exact_browser_binding(named_case):
    case = named_case
    for payload in (
        {},
        {"recipient_user_id": str(case.ids["guest"]), "confirmation_id": None},
        {"recipient_user_id": str(case.ids["guest"]), "confirmation_id": str(uuid4())},
    ):
        response = case.client.post(
            f"{case.prefix}/invitations",
            headers=_headers("owner", key="bad-shape"),
            json=payload,
        )
        assert response.status_code == 422
    with case.workspace_db() as session:
        guest = session.get(User, case.ids["guest"])
        guest.status = UserStatus.DISABLED
        session.commit()
    assert _invite(case, case.ids["guest"]).status_code == 409
    with case.workspace_db() as session:
        session.get(User, case.ids["guest"]).status = UserStatus.ACTIVE
        session.commit()

    invited = _invite(case, case.ids["guest"])
    assert invited.status_code == 200
    persisted = invited.json()
    collaboration = persisted["collaboration"]
    invite_id = collaboration["id"]
    assert collaboration["state"] == "invited"
    assert datetime.fromisoformat(collaboration["invitation_expires_at"]) > datetime.now(
        timezone.utc
    )
    assert not collaboration["capabilities"]["connect"]
    assert _invite(case, case.ids["guest"]).json() == persisted
    assert _invite(case, case.ids["other"]).json()["error"]["code"] == "COLLABORATION_KEY_REUSED"
    assert [_["id"] for _ in _overview(case, "guest-alt")["invitations"]] == [invite_id]
    assert _overview(case, "other")["invitations"] == []
    assert _pending(case, "guest-alt").json() == {"pending_count": 1}
    assert _pending(case, "other").json() == {"pending_count": 0}
    assert _pending(case, "owner").json() == {"pending_count": 0}
    assert case.gateway.operations == []
    accept_path = f"/api/v1/collaboration/invitations/{invite_id}/accept"
    assert case.client.post(accept_path, headers=_headers("other", key="wrong")).status_code == 404

    accepted = case.client.post(accept_path, headers=_headers("guest-alt", key="accept"))
    assert accepted.status_code == 200
    view = accepted.json()["collaboration"]
    assert view["input_mode"] == "shared" and view["writer"] is None
    assert view["invitation_expires_at"] is None and view["capabilities"]["connect"]
    assert _pending(case, "guest").json() == {"pending_count": 0}
    assert [operation.kind for operation in case.gateway.operations] == ["prepare"]
    assert (
        case.client.post(
            f"/api/v1/collaborations/{invite_id}/connections",
            headers=_headers("guest", key="other-browser"),
            json={"expected_epoch": 1},
        ).status_code
        == 404
    )


def test_guest_leave_preserves_the_owners_shared_desktop(named_case):
    case = named_case
    invited = _invite(case, case.ids["guest"]).json()["collaboration"]
    invite_id = invited["id"]
    accepted = case.client.post(
        f"/api/v1/collaboration/invitations/{invite_id}/accept",
        headers=_headers("guest", key="accept"),
    )
    assert accepted.status_code == 200
    endpoint = f"/api/v1/collaborations/{invite_id}"
    forbidden = case.client.post(
        f"{endpoint}/end", headers=_headers("guest", key="forbidden-end"), json={"release": True}
    )
    assert forbidden.status_code == 404
    left = case.client.post(f"{endpoint}/leave", headers=_headers("guest", key="leave"))
    assert left.status_code == 200
    assert not left.json()["collaboration"]["capabilities"]["connect"]
    assert [operation.kind for operation in case.gateway.operations] == ["prepare", "leave"]
    with case.workspace_db() as session:
        row = session.get(WorkspaceCollaboration, UUID(invite_id))
        assert row.guest_left_at is not None and row.active_parent_id is not None
        assert not row.release_after_close
        assert session.get(WorkspaceLease, row.lease_id).status == WorkspaceLeaseStatus.IN_USE


def test_expired_direct_invite_never_creates_transport(named_case):
    case = named_case
    invited = _invite(case, case.ids["guest"]).json()["collaboration"]
    assert _pending(case, "guest").json() == {"pending_count": 1}
    with case.workspace_db() as session:
        row = session.get(WorkspaceCollaboration, UUID(invited["id"]))
        assert row.guest_auth_session_id is None
        row.invitation_expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
    assert _overview(case, "guest")["invitations"] == []
    assert _pending(case, "guest").json() == {"pending_count": 0}
    result = case.client.post(
        f"/api/v1/collaboration/invitations/{invited['id']}/accept",
        headers=_headers("guest", key="expired"),
    )
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "COLLABORATION_INVITATION_EXPIRED"
    assert case.gateway.operations == []


def test_pending_count_drops_owner_ended_invitation(named_case):
    case = named_case
    invite = _invite(case, case.ids["guest"]).json()["collaboration"]
    assert _pending(case, "guest").json() == {"pending_count": 1}

    ended = case.client.post(
        f"/api/v1/collaborations/{invite['id']}/end",
        headers=_headers("owner", key="end-invitation"),
        json={"release": False},
    )
    assert ended.status_code == 200
    assert ended.json()["collaboration"]["state"] == "closed"
    assert _pending(case, "guest").json() == {"pending_count": 0}
    assert _overview(case, "guest")["invitations"] == []
    assert case.gateway.operations == []


def test_pending_count_is_select_only_and_does_not_resolve_gateway(named_case, monkeypatch):
    case = named_case
    assert _invite(case, case.ids["guest"]).status_code == 200
    case.app.dependency_overrides[_gateway] = lambda: pytest.fail("Count must not resolve Gateway")
    statements: list[str] = []

    def capture(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.strip().upper())

    engine = case.workspace_db.kw["bind"]
    event.listen(engine, "before_cursor_execute", capture)
    try:
        result = _pending(case, "guest")
        assert result.status_code == 200
        assert result.headers["Cache-Control"] == "no-store"
        assert result.json() == {"pending_count": 1}
        monkeypatch.setattr(get_settings(), "collaboration_enabled", False)
        assert _pending(case, "guest").json() == {"pending_count": 0}
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert statements and all(sql.startswith("SELECT ") for sql in statements)
    assert case.gateway.operations == []
    assert _pending(case, "admin").status_code == 403
    assert case.client.get("/api/v1/me/collaborations/pending-count").status_code == 401


def test_pending_invitations_filter_newer_ineligible_rows_before_any_list_limit(named_case):
    case = named_case
    invited = _invite(case, case.ids["guest"]).json()["collaboration"]
    with case.workspace_db() as session:
        current = session.get(WorkspaceCollaboration, UUID(invited["id"]))
        lease = session.get(WorkspaceLease, current.lease_id)
        now = utcnow()
        assert now < current.invitation_expires_at
        for index in range(21):
            # A previous disconnected parent can still have an invite row pending
            # cleanup. Its newer row must not push the eligible invite off the list.
            parent = RemoteSession(
                lease_id=lease.id,
                guacamole_session_id=str(uuid4()),
                connected_at=now - timedelta(seconds=2),
                disconnected_at=now - timedelta(seconds=1),
            )
            session.add(parent)
            session.flush()
            session.add(
                WorkspaceCollaboration(
                    lease_id=lease.id,
                    instance_id=lease.workspace_instance_id,
                    remote_session_id=parent.id,
                    active_parent_id=parent.id,
                    launch_reference=f"disconnected-parent-{index}",
                    original_tunnel_id=parent.guacamole_session_id,
                    owner_user_id=current.owner_user_id,
                    owner_auth_session_id=current.owner_auth_session_id,
                    guest_user_id=current.guest_user_id,
                    state="invited",
                    invitation_expires_at=now + timedelta(minutes=1),
                    created_at=now,
                )
            )
        session.commit()

    assert _pending(case, "guest").json() == {"pending_count": 1}
    assert [item["id"] for item in _overview(case, "guest")["invitations"]] == [invited["id"]]
    assert case.gateway.operations == []


def test_overview_caps_display_without_capping_pending_count(named_case, monkeypatch):
    case = named_case
    eligible_ids = [uuid4() for _ in range(21)]
    visited = []

    def eligible_rows(_session, user_id):
        assert user_id == case.ids["guest"]
        for row_id in eligible_ids:
            visited.append(row_id)
            yield (
                SimpleNamespace(id=row_id, lease_id=uuid4(), invitation_expires_at=utcnow()),
                "Synthetic sender",
            )

    monkeypatch.setattr("app.api.collaboration._received_invitations", eligible_rows)
    assert _pending(case, "guest").json() == {"pending_count": 21}
    assert visited == eligible_ids

    visited.clear()
    assert [item["id"] for item in _overview(case, "guest")["invitations"]] == [
        str(row_id) for row_id in eligible_ids[:20]
    ]
    assert visited == eligible_ids[:20]
