from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from test_workspace_leases import _seed
from test_workspace_leases import workspace_db as _workspace_db_fixture

from app.api.auth import _hash_secret
from app.api.collaboration import _gateway
from app.api.dependencies import get_db
from app.collaboration import service
from app.collaboration.gateway import Handoff, Snapshot
from app.core.config import Settings, get_settings
from app.db.models import (
    AuditLog,
    AuthSession,
    CollaborationOperation,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    LdapIdentityState,
    RemoteSession,
    User,
    UserIdentity,
    UserIdentityProvider,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.guacamole.provider import FakeGuacamoleProvider
from app.guacamole.service import launch_lease
from app.main import create_app
from app.tasks.guacamole_revoke import _finalize_releasing_leases
from app.workspaces.service import (
    acquire_lease,
    complete_release,
    expire_due_leases,
    mark_disconnected,
    mark_in_use,
    release_lease,
)

workspace_db = _workspace_db_fixture


class GatewayFixture:
    def __init__(self):
        self.operations = []
        self.grant = uuid4()

    def operation(self, command):
        self.operations.append(command)
        if command.kind == "prepare":
            assert command.actor == "owner"
            return Snapshot(state="active", epoch=1, revision=2, writer="owner")
        if command.kind == "grant":
            return Snapshot(
                state="active",
                epoch=1,
                revision=3,
                writer="owner",
                grant_reference=self.grant,
            )
        return Snapshot(state="active", epoch=1, revision=2, writer="owner")

    def browser_handoff(self, grant_reference, browser_session):
        assert grant_reference == self.grant and browser_session is None
        return Handoff(
            browser_ticket="test-rdp-ticket-private",
            browser_session="test-rdp-browser-private",
            max_age_seconds=86400,
        )


def _seed_collaboration_parent(session, owner, environment, instance, launch_reference):
    lease = acquire_lease(
        session,
        environment_id=environment.id,
        user_id=owner.id,
        reason="Collaboration fixture",
        idempotency_key="collaboration-lease",
    )
    session.get(WorkspaceInstance, instance.id).collaboration_enabled = True
    mark_in_use(session, lease.id, actor_user_id=owner.id)
    parent = RemoteSession(
        lease_id=lease.id,
        guacamole_session_id=str(uuid4()),
        connection_id=instance.guacamole_connection_id,
        launch_reference=launch_reference,
        connect_event_id=uuid4(),
        ticket_digest="a" * 64,
        browser_session_digest="b" * 64,
    )
    session.add_all(
        [
            parent,
            GuacamoleLaunchIntent(
                lease_id=lease.id,
                connection_id=parent.connection_id,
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
    return lease, parent


def _collaboration_client(workspace_db, gateway):
    application = create_app()

    def override_db():
        with workspace_db() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[_gateway] = lambda: gateway
    return TestClient(application, base_url="https://testserver")


@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize(
    ("enabled", "mode", "file_policy", "file_collaboration", "catalog_digest", "expect_tracking"),
    [
        (True, "https", False, False, None, True),
        (False, "https", False, False, None, False),
        (True, "http", False, False, None, False),
        (True, "https", True, False, None, False),
        (True, "https", True, True, None, True),
        (True, "https", False, False, "a" * 64, False),
    ],
)
def test_launch_tracking_defaults_on_for_an_eligible_managed_lease(
    workspace_db,
    monkeypatch,
    enabled,
    mode,
    pooled,
    file_policy,
    file_collaboration,
    catalog_digest,
    expect_tracking,
):
    class LaunchProvider(FakeGuacamoleProvider):
        def launch(self, **kwargs):
            assert kwargs["collaboration_tracking"] is expect_tracking
            return super().launch(**kwargs)

    settings = get_settings()
    monkeypatch.setattr(settings, "collaboration_enabled", enabled)
    monkeypatch.setattr(settings, "collaboration_file_transfer_enabled", file_collaboration)
    monkeypatch.setattr(settings, "browser_transport_mode", mode)
    owner, _admin, environment, instance, _ = _seed(workspace_db, pooled=pooled)
    with workspace_db() as session:
        instance_row = session.get(WorkspaceInstance, instance.id)
        assert instance_row is not None and instance_row.collaboration_enabled is False
        lease = acquire_lease(
            session,
            environment_id=environment.id,
            user_id=owner.id,
            reason="Collaboration fixture",
            idempotency_key="test-tracking-lease",
        )
        if file_policy:
            lease.file_upload_enabled = True
            lease.transfer_directory_name = uuid4().hex
            session.commit()
        result = launch_lease(
            session,
            lease_id=lease.id,
            user_id=owner.id,
            idempotency_key="test-tracking-launch",
            provider=LaunchProvider(),
            catalog_digest=catalog_digest,
        )
        assert result.intent.collaboration_tracking is expect_tracking


def test_active_desktop_still_requires_positive_tracking(workspace_db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "collaboration_enabled", True)
    monkeypatch.setattr(settings, "browser_transport_mode", "https")
    owner, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease, parent = _seed_collaboration_parent(
            session, owner, environment, instance, "tracking-boundary"
        )
        instance_row = session.get(WorkspaceInstance, instance.id)
        assert instance_row is not None
        instance_row.collaboration_enabled = False
        session.commit()
        assert service.collaboration_available(session, lease)

        intent = session.scalar(
            select(GuacamoleLaunchIntent).where(
                GuacamoleLaunchIntent.launch_reference == parent.launch_reference
            )
        )
        assert intent is not None
        intent.collaboration_tracking = False
        session.commit()
        assert not service.collaboration_available(session, lease)


@pytest.mark.parametrize(
    "worker_auth", ["fresh", "expired", "disabled_policy", "wrong_directory", "revoked_auth"]
)
def test_revoke_worker_reconciles_ldap_owner_invitation_without_directory_access(
    workspace_db,
    monkeypatch,
    worker_auth,
):
    directory_id = str(uuid4())
    recheck_seconds = 120
    expected_open = worker_auth == "fresh"
    settings = get_settings()
    monkeypatch.setattr(settings, "collaboration_enabled", True)
    monkeypatch.setattr(settings, "collaboration_file_transfer_enabled", True)
    monkeypatch.setattr(settings, "browser_transport_mode", "https")
    monkeypatch.setattr(settings, "ldap_enabled", True)
    monkeypatch.setattr(settings, "ldap_directory_id", directory_id)
    monkeypatch.setattr(settings, "ldap_recheck_seconds", recheck_seconds)
    monkeypatch.setattr(
        "app.auth.domain_sessions.directory_for",
        lambda *_args: pytest.fail("The test must not contact a directory server"),
    )
    owner, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        guest = User(name="Local guest fixture")
        session.add(guest)
        session.flush()
        guid = uuid4()
        identity = f"{directory_id}:{guid}"
        owner_auth = AuthSession(
            user_id=owner.id,
            provider=UserIdentityProvider.LDAP,
            token_hash=_hash_secret("ldap-owner-fixture"),
            expires_at=utcnow() + timedelta(minutes=10),
            ldap_verified_at=utcnow(),
            ldap_identity_key=identity,
        )
        session.add_all(
            [
                owner_auth,
                LdapIdentityState(
                    user_id=owner.id,
                    directory_id=directory_id,
                    object_guid=guid,
                    login_name="directory-owner-fixture",
                ),
                UserIdentity(
                    user_id=owner.id,
                    provider=UserIdentityProvider.LDAP,
                    external_id=identity,
                ),
                AuthSession(
                    user_id=guest.id,
                    provider=UserIdentityProvider.LOCAL,
                    token_hash=_hash_secret("local-guest-fixture"),
                    expires_at=utcnow() + timedelta(minutes=10),
                ),
            ]
        )
        lease, _ = _seed_collaboration_parent(
            session, owner, environment, instance, "fixture-ldap-launch"
        )
        lease.file_upload_enabled = True
        lease.file_download_enabled = True
        lease.transfer_directory_name = uuid4().hex
        session.commit()
        lease_id, owner_auth_id = lease.id, owner_auth.id

    gateway = GatewayFixture()
    with _collaboration_client(workspace_db, gateway) as client:
        owner_cookie = {"Cookie": "platform_session=ldap-owner-fixture"}
        guest_cookie = {"Cookie": "platform_session=local-guest-fixture"}
        pairing = client.post("/api/v1/collaboration/pairing-codes", headers=guest_cookie)
        assert pairing.status_code == 200
        prefix = f"/api/v1/leases/{lease_id}/collaboration"
        confirmed = client.post(
            f"{prefix}/recipient-confirmations",
            headers=owner_cookie,
            json={"code": pairing.json()["code"]},
        )
        assert confirmed.status_code == 200
        invited = client.post(
            f"{prefix}/invitations",
            headers={**owner_cookie, "Idempotency-Key": "ldap-owner-invite"},
            json={"confirmation_id": confirmed.json()["confirmation_id"]},
        )
        assert invited.status_code == 200
        invitation = invited.json()["collaboration"]
        assert invitation["state"] == "invited"

        # A separate revoke-worker settings instance contains only directory
        # policy, with no endpoint, query account, password or CA.
        worker_settings = Settings(
            _env_file=None,
            database_url=SecretStr("sqlite://"),
            environment="development",
            collaboration_enabled=True,
            collaboration_file_transfer_enabled=True,
            browser_transport_mode="https",
            auth_cookie_secure=True,
            ldap_enabled=worker_auth != "disabled_policy",
            ldap_directory_id=str(uuid4()) if worker_auth == "wrong_directory" else directory_id,
            ldap_recheck_seconds=recheck_seconds,
            ldap_host="",
            ldap_base_dn="",
            ldap_query_username="",
            ldap_query_password_file="",
            ldap_ca_file="",
        )
        with workspace_db() as session, monkeypatch.context() as worker:
            owner_token = session.get(AuthSession, owner_auth_id)
            assert owner_token is not None
            if worker_auth == "expired":
                owner_token.ldap_verified_at = utcnow() - timedelta(seconds=recheck_seconds + 1)
            elif worker_auth == "revoked_auth":
                owner_token.revoked_at = utcnow()
            session.commit()
            worker.setattr(service, "get_settings", lambda: worker_settings)
            _finalize_releasing_leases(session, now=utcnow(), settings=worker_settings)
            row = session.scalars(
                select(WorkspaceCollaboration).where(WorkspaceCollaboration.lease_id == lease_id)
            ).one()
            assert row.state == ("invited" if expected_open else "closed")
            assert (row.active_parent_id is not None) is expected_open

        overview = client.get("/api/v1/me/collaborations", headers=guest_cookie)
        assert overview.status_code == 200
        assert [item["id"] for item in overview.json()["invitations"]] == (
            [invitation["id"]] if expected_open else []
        )
        if expected_open:
            accepted = client.post(
                f"/api/v1/collaboration/invitations/{invitation['id']}/accept",
                headers={**guest_cookie, "Idempotency-Key": "ldap-owner-accept"},
            )
            assert accepted.status_code == 200
            assert accepted.json()["collaboration"]["state"] == "active"


@pytest.mark.parametrize(
    "stop_reason",
    [
        "owner-release",
        "owner-keep",
        "owner-keep-disconnect-first",
        "disconnect",
        "force",
        "expire",
        "expire-recheck",
        "owner-logout",
        "owner-timeout",
        "guest-leave",
        "guest-leave-expire",
    ],
)
def test_collaboration_uses_bound_identities_and_both_closure_receipts(
    workspace_db,
    monkeypatch,
    stop_reason,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "collaboration_enabled", True)
    monkeypatch.setattr(settings, "browser_transport_mode", "https")
    monkeypatch.setattr(settings, "guacamole_control_key", SecretStr("test-key"))
    owner, admin, environment, instance, _ = _seed(workspace_db)
    launch_reference = "synthetic-collaboration-launch"
    with workspace_db() as session:
        guest = User(name="研发验证账号")
        stranger = User(name="未受邀账号")
        session.add_all([guest, stranger])
        session.flush()
        actors = (
            (owner, "owner"),
            (admin, "admin"),
            (guest, "guest"),
            (guest, "guest-other"),
            (stranger, "stranger"),
        )
        for user, label in actors:
            session.add(
                AuthSession(
                    user_id=user.id,
                    token_hash=_hash_secret(label + "-test-token"),
                    expires_at=utcnow() + timedelta(minutes=10),
                )
            )
        lease, parent = _seed_collaboration_parent(
            session, owner, environment, instance, launch_reference
        )
        lease_id, parent_id = lease.id, parent.id
        original_tunnel = parent.guacamole_session_id

    gateway = GatewayFixture()
    with _collaboration_client(workspace_db, gateway) as client:

        def write(path, label, *, payload=None, key=None):
            headers = {"Cookie": f"platform_session={label}-test-token"}
            if key:
                headers["Idempotency-Key"] = key
            return client.post("/api/v1/" + path, json=payload, headers=headers)

        def desktop(label, *, invite=None, target=lease_id, include_expiry=False):
            headers = {"Cookie": f"platform_session={label}-test-token"} if label else {}
            params = {"collaboration_id": invite} if invite else {}
            if include_expiry:
                params["include_expiry"] = "true"
            return client.get(
                f"/api/v1/leases/{target}/desktop-exit",
                params=params,
                headers=headers,
            )

        pair = write("collaboration/pairing-codes", "guest").json()["code"]
        prefix = f"leases/{lease_id}/collaboration"
        confirmation = write(f"{prefix}/recipient-confirmations", "owner", payload={"code": pair})
        assert confirmation.json()["display_name"] == "研发验证账号"
        invitation = {"confirmation_id": confirmation.json()["confirmation_id"]}
        invite = write(f"{prefix}/invitations", "owner", payload=invitation, key="original-invite")
        assert invite.status_code == 200
        replay = write(f"{prefix}/invitations", "owner", payload=invitation, key="original-invite")
        assert invite.json()["operation_id"] == replay.json()["operation_id"]
        assert (
            write(
                f"{prefix}/invitations",
                "owner",
                payload={"confirmation_id": str(uuid4())},
                key="original-invite",
            ).status_code
            == 409
        )
        collaboration_id = invite.json()["collaboration"]["id"]
        assert desktop("guest", invite=collaboration_id).status_code == 404
        overview_path = "/api/v1/me/collaborations"
        read_owner = client.get(
            overview_path, headers={"Cookie": "platform_session=owner-test-token"}
        )
        assert read_owner.json()["collaborations"][0]["state"] == "invited"
        accept = f"collaboration/invitations/{collaboration_id}/accept"
        assert write(accept, "stranger", key="unexpected-accept").status_code == 404
        accepted = write(accept, "guest", key="original-accept").json()["collaboration"]
        assert accepted["input_mode"] == "shared" and accepted["writer"] is None
        assert not accepted["capabilities"]["transfer"] and not accepted["capabilities"]["reclaim"]
        assert gateway.operations[0].original_tunnel_id == str(original_tunnel)

        collaboration = f"collaborations/{collaboration_id}"
        connected = write(
            f"{collaboration}/connections",
            "guest",
            payload={"expected_epoch": 1},
            key="original-grant",
        )
        assert connected.json()["handoff_path"] == "/guacamole/"
        assert all(
            "HttpOnly" in value and "Secure" in value and "SameSite=strict" in value
            for value in connected.headers.get_list("set-cookie")
        )
        assert "test-rdp-" not in connected.text
        for view in (desktop("owner"), desktop("guest", invite=collaboration_id)):
            assert view.json() == {"state": "active"}
            assert view.headers["Cache-Control"] == "no-store"
        owner_timing = desktop("owner", include_expiry=True)
        guest_timing = desktop("guest", invite=collaboration_id, include_expiry=True)
        for view, can_renew in ((owner_timing, True), (guest_timing, False)):
            assert view.status_code == 200
            assert view.headers["Cache-Control"] == "no-store"
            assert view.json()["state"] == "active"
            timing = view.json()["lease_expiry"]
            assert timing["can_renew"] is can_renew
            assert timing["server_time"].endswith("Z") and timing["expected_end_at"].endswith("Z")
            assert datetime.fromisoformat(timing["server_time"]) < datetime.fromisoformat(
                timing["expected_end_at"]
            )
        assert owner_timing.json()["lease_expiry"]["expected_end_at"] == guest_timing.json()[
            "lease_expiry"
        ]["expected_end_at"]
        anonymous = desktop(None, include_expiry=True)
        assert anonymous.status_code == 401 and "lease_expiry" not in anonymous.json()
        for label in ("owner", "guest-other", "stranger"):
            unrelated = desktop(label, invite=collaboration_id, include_expiry=True)
            assert unrelated.status_code == 404 and "lease_expiry" not in unrelated.json()
        assert desktop("guest").status_code == 404
        assert desktop("guest", invite=collaboration_id, target=uuid4()).status_code == 404
        replay = write(
            f"{collaboration}/connections",
            "guest",
            payload={"expected_epoch": 1},
            key="original-grant",
        )
        assert replay.json()["handoff_path"] is None
        assert not replay.headers.get_list("set-cookie")

        control = {"target": "guest", "expected_epoch": 1}
        calls = list(gateway.operations)
        assert (
            write(
                f"{collaboration}/control",
                "stranger",
                payload=control,
                key="forbidden-control",
            ).status_code
            == 404
        )
        for member in ("owner", "guest"):
            retired = write(
                f"{collaboration}/control", member, payload=control, key="retired-control"
            )
            assert retired.status_code == 409
            assert retired.json()["error"]["code"] == "COLLABORATION_SHARED_INPUT"
        assert gateway.operations == calls
        with workspace_db() as session:
            assert "control" not in session.scalars(select(CollaborationOperation.kind)).all()
            collaboration_row = session.scalar(
                select(WorkspaceCollaboration).where(WorkspaceCollaboration.lease_id == lease_id)
            )
            assert collaboration_row.state == "active" and collaboration_row.epoch == 1
        authorization_path = "/api/v1/guacamole/collaboration/authorization"
        session_binding = {
            "collaboration_id": collaboration_id,
            "lease_id": str(lease_id),
            "launch_reference": launch_reference,
        }
        auth = {"X-Guacamole-Control-Key": "test-key"}
        approved = client.post(authorization_path, json=session_binding, headers=auth).json()
        assert approved["owner_valid"] is True and approved["guest_valid"] is True
        assert approved["owner_max_age_ms"] == approved["guest_max_age_ms"] == 10000
        with workspace_db() as session:
            guest_digest = _hash_secret("guest-test-token")
            guest_session = session.scalar(
                select(AuthSession).where(AuthSession.token_hash == guest_digest)
            )
            assert guest_session is not None
            guest_session.expires_at = utcnow() + timedelta(seconds=3)
            session.commit()
            near_guest_expiration = client.post(
                authorization_path,
                json=session_binding,
                headers=auth,
            ).json()
            assert near_guest_expiration["owner_max_age_ms"] == 10000
            assert 0 < near_guest_expiration["guest_max_age_ms"] <= 3000
            guest_session.expires_at = utcnow() + timedelta(minutes=10)
            session.commit()

        if stop_reason in {"guest-leave", "guest-leave-expire"}:
            renewed = write(
                f"leases/{lease_id}/renew",
                "owner",
                payload={"duration_minutes": 30, "idempotency_key": "expiry-readback-renew"},
            )
            assert renewed.status_code == 200
            new_deadline = renewed.json()["expected_end_at"]
            assert datetime.fromisoformat(new_deadline) > datetime.fromisoformat(
                owner_timing.json()["lease_expiry"]["expected_end_at"]
            )
            assert desktop("owner", include_expiry=True).json()["lease_expiry"][
                "expected_end_at"
            ] == new_deadline
            assert desktop("guest", invite=collaboration_id, include_expiry=True).json()[
                "lease_expiry"
            ]["expected_end_at"] == new_deadline
            left = write(f"{collaboration}/leave", "guest", key="guest-leave")
            assert left.status_code == 200
            assert desktop("guest", invite=collaboration_id, include_expiry=True).json() == {
                "state": "collaboration_ended"
            }
            assert desktop("owner").json() == {"state": "active"}
            if stop_reason == "guest-leave":
                return
        if stop_reason in {"owner-release", "owner-keep", "owner-keep-disconnect-first"}:
            release = stop_reason == "owner-release"
            closed = write(
                f"{collaboration}/end", "owner", payload={"release": release}, key="original-stop"
            )
            assert closed.json()["collaboration"]["state"] == "stopping"
            pending = WorkspaceLeaseStatus.IN_USE
            terminal = (
                WorkspaceLeaseStatus.RELEASED if release else WorkspaceLeaseStatus.DISCONNECTED
            )
            if stop_reason == "owner-keep-disconnect-first":
                # Model an ordinary close receipt persisted before the
                # collaboration's stop witness and revoke have joined.
                with workspace_db() as session:
                    transport = session.get(RemoteSession, parent_id)
                    transport.disconnected_at = utcnow()
                    transport.disconnect_reason = "unknown"
                    mark_disconnected(session, lease_id, actor_user_id=owner.id)
                pending = WorkspaceLeaseStatus.DISCONNECTED
        elif stop_reason == "owner-timeout":
            path = "/api/v1/guacamole/collaboration/owner-timeout"
            generation = uuid4()
            timeout = {
                **session_binding, "original_tunnel_id": str(original_tunnel),
                "runtime_generation": str(generation), "epoch": 1,
            }
            assert client.post(path, json=timeout).status_code == 401
            assert client.post(path, json=timeout, headers=auth).status_code == 409
            observed = Snapshot(
                state="unknown", epoch=1, revision=15, owner_timed_out=True,
                runtime_generation=generation,
            )
            prepare = next(item for item in gateway.operations if item.kind == "prepare")

            def inspect_original(command):
                assert command.kind == "inspect" and command.operation_id == prepare.operation_id
                return observed

            monkeypatch.setattr(gateway, "operation", inspect_original)
            assert client.post(path, json=timeout, headers=auth).status_code == 409
            with workspace_db() as session:
                current = session.get(WorkspaceCollaboration, UUID(collaboration_id))
                assert current.state == "active" and current.stop_generation is None
                current.last_operation_id = uuid4()
                session.commit()
            observed.operation_observed = True
            for field in ("runtime_generation", "original_tunnel_id", "lease_id"):
                wrong = timeout | {field: str(uuid4())}
                assert client.post(path, json=wrong, headers=auth).status_code == 409
            for _ in range(2):
                assert client.post(path, json=timeout, headers=auth).json() == {
                    "acknowledged": True
                }
            with workspace_db() as session:
                assert len(session.scalars(select(AuditLog).where(
                    AuditLog.action == "COLLABORATION_OWNER_ABSENT"
                )).all()) == 1
            pending, terminal = WorkspaceLeaseStatus.IN_USE, WorkspaceLeaseStatus.DISCONNECTED
        elif stop_reason in {"disconnect", "owner-logout"}:
            if stop_reason == "disconnect":
                closed = write(
                    f"leases/{lease_id}/disconnect", "owner", payload={"idempotency_key": "stop"}
                )
                assert closed.json()["status"] == "IN_USE"
            else:
                with workspace_db() as session:
                    owner_session = session.scalar(
                        select(AuthSession).where(
                            AuthSession.user_id == owner.id,
                        )
                    )
                    assert owner_session is not None
                    owner_session.revoked_at = utcnow()
                    session.commit()
                revoked = client.post(authorization_path, json=session_binding, headers=auth).json()
                assert revoked == {
                    "owner_valid": False,
                    "guest_valid": False,
                    "owner_max_age_ms": 0,
                    "guest_max_age_ms": 0,
                }
            pending, terminal = WorkspaceLeaseStatus.IN_USE, WorkspaceLeaseStatus.DISCONNECTED
        else:
            pending = WorkspaceLeaseStatus.RELEASING
            with workspace_db() as session:
                if stop_reason == "force":
                    release_lease(
                        session,
                        lease_id=lease_id,
                        user_id=admin.id,
                        force=True,
                        release_reason="synthetic force release fixture",
                    )
                    terminal = WorkspaceLeaseStatus.FORCE_RELEASED
                else:
                    due_lease = session.get(WorkspaceLease, lease_id)
                    due_lease.started_at = utcnow() - timedelta(minutes=1)
                    due_lease.expected_end_at = utcnow() - timedelta(seconds=1)
                    session.commit()
                    # A scheduled deadline is not the durable release result.
                    assert desktop("owner", include_expiry=True).json() == {"state": "active"}
                    due_guest = desktop("guest", invite=collaboration_id, include_expiry=True)
                    assert due_guest.json() == {
                        "state": (
                            "collaboration_ended"
                            if stop_reason == "guest-leave-expire"
                            else "active"
                        )
                    }
                    expire_due_leases(session, now=utcnow())
                    terminal = WorkspaceLeaseStatus.EXPIRED
        assert desktop("guest", invite=collaboration_id, include_expiry=True).json() == {
            "state": "collaboration_ended" if stop_reason == "guest-leave-expire" else "ending"
        }
        if stop_reason != "owner-logout":
            assert desktop("owner").json() == {"state": "ending"}
        with workspace_db() as session:
            row = session.get(WorkspaceCollaboration, collaboration_id)
            assert row is not None and row.state == "stopping"
            evidence = {
                "collaboration_id": collaboration_id,
                "lease_id": str(lease_id),
                "launch_reference": launch_reference,
                "original_tunnel_id": str(original_tunnel),
                "stop_generation": str(row.stop_generation),
                "operation_id": str(row.stop_operation_id),
                "runtime_generation": str(uuid4()),
                "witness_id": str(uuid4()),
            }

        closure_url = "/api/v1/guacamole/collaboration/closed"
        assert client.post(closure_url, json=evidence).status_code == 401
        auth = {"X-Guacamole-Control-Key": "test-key"}
        wrong = evidence | {"operation_id": str(uuid4())}
        assert client.post(closure_url, json=wrong, headers=auth).status_code == 409
        if stop_reason == "expire-recheck":
            path = f"admin/workspace-leases/{lease_id}/release-recovery/recheck"
            assert write(path, "owner").status_code == 403
            assert write(path, "admin").status_code == 409
            with workspace_db() as session:
                revoke = session.scalar(
                    select(GuacamoleRevokeOutbox).where(
                        GuacamoleRevokeOutbox.launch_reference == launch_reference
                    )
                )
                revoke.status = "SUCCEEDED"
                session.commit()
                service.reconcile_workspaces(session, limit=10)
                assert session.get(RemoteSession, parent_id).disconnected_at is None
                assert session.get(WorkspaceLeaseSlot, instance.id) is not None
            pending_result = write(path, "admin")
            assert pending_result.json()["blocker_reason"] == "COLLABORATION_CLOSE_PENDING"
            assert gateway.operations[-1].kind == "inspect"
            snapshot = Snapshot(
                state="closed", epoch=1, revision=4,
                stop_operation_id=UUID(evidence["operation_id"]),
                stop_generation=uuid4(),
                runtime_generation=UUID(evidence["runtime_generation"]),
                witness_id=UUID(evidence["witness_id"]),
            )
            monkeypatch.setattr(gateway, "operation", lambda command: snapshot)
            assert write(path, "admin").status_code == 409
            snapshot.stop_generation = UUID(evidence["stop_generation"])
            assert write(path, "admin").json()["blocker_reason"] == "COLLABORATION_FINALIZING"
            with workspace_db() as session:
                assert session.scalar(select(AuditLog).where(
                    AuditLog.actor_user_id == admin.id,
                    AuditLog.action == "COLLABORATION_CLOSE_RECHECK_REQUESTED",
                ))
                service.reconcile_workspaces(session, limit=10)
                complete_release(session, lease_id)
                assert session.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.EXPIRED
                assert session.get(WorkspaceLeaseSlot, instance.id) is None
            return
        assert client.post(closure_url, json=evidence, headers=auth).json() == {
            "acknowledged": True
        }

    with workspace_db() as session:
        service.reconcile_workspaces(session, limit=10)
        transport = session.get(RemoteSession, parent_id)
        if stop_reason == "owner-keep-disconnect-first":
            assert transport.disconnected_at is not None
            assert transport.disconnect_reason == "unknown"
        else:
            assert transport.disconnected_at is None
        assert session.get(WorkspaceLease, lease_id).status == pending
        assert session.get(WorkspaceLeaseSlot, instance.id) is not None
        revoke = session.scalar(
            select(GuacamoleRevokeOutbox).where(
                GuacamoleRevokeOutbox.launch_reference == launch_reference,
            )
        )
        assert revoke is not None
        revoke.status = "SUCCEEDED"
        session.commit()
        if stop_reason == "owner-release":
            lease = session.get(WorkspaceLease, lease_id)
            row = session.get(WorkspaceCollaboration, collaboration_id)
            assert service.finish_closure(session, lease, row)
            with _collaboration_client(workspace_db, gateway) as client:
                assert desktop("owner").json() == {"state": "ending"}
                assert desktop("guest", invite=collaboration_id).json() == {"state": "ending"}
        service.reconcile_workspaces(session, limit=10)
        transport = session.get(RemoteSession, parent_id)
        assert transport.disconnected_at is not None
        if stop_reason == "owner-keep-disconnect-first":
            assert transport.disconnect_reason == "unknown"
        if pending == WorkspaceLeaseStatus.RELEASING:
            complete_release(session, lease_id)
        assert session.get(WorkspaceLease, lease_id).status == terminal
        slot = session.get(WorkspaceLeaseSlot, instance.id)
        assert (slot is not None) == (terminal == WorkspaceLeaseStatus.DISCONNECTED)

    with _collaboration_client(workspace_db, gateway) as client:
        if terminal == WorkspaceLeaseStatus.DISCONNECTED:
            assert desktop("guest", invite=collaboration_id).json() == {
                "state": "collaboration_ended"
            }
            if stop_reason != "owner-logout":
                assert desktop("owner").json() == {"state": "collaboration_ended_reconnectable"}
        else:
            expected = {"state": terminal.value.lower()}
            assert desktop("guest", invite=collaboration_id, include_expiry=True).json() == expected
            assert desktop("owner", include_expiry=True).json() == expected
