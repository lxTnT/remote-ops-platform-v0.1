from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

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
from app.core.config import get_settings
from app.db.models import (
    AuthSession,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    RemoteSession,
    User,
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
from app.workspaces.service import (
    acquire_lease,
    complete_release,
    expire_due_leases,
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
        if command.kind == "control":
            return Snapshot(state="switching", epoch=1, revision=4)
        return Snapshot(state="active", epoch=1, revision=2, writer="owner")

    def browser_handoff(self, grant_reference, browser_session):
        assert grant_reference == self.grant and browser_session is None
        return Handoff(
            browser_ticket="test-rdp-ticket-private",
            browser_session="test-rdp-browser-private",
            max_age_seconds=86400,
        )


@pytest.mark.parametrize(
    ("enabled", "mode", "instance_opt_in", "file_policy", "file_collaboration", "expect_tracking"),
    [
        (True, "https", True, False, False, True),
        (False, "https", True, False, False, False),
        (True, "http", True, False, False, False),
        (True, "https", False, False, False, False),
        (True, "https", True, True, False, False),
        (True, "https", True, True, True, True),
    ],
)
def test_launch_tracking_requires_an_eligible_instance_and_lease(
    workspace_db,
    monkeypatch,
    enabled,
    mode,
    instance_opt_in,
    file_policy,
    file_collaboration,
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
    owner, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        instance_row = session.get(WorkspaceInstance, instance.id)
        assert instance_row is not None
        instance_row.collaboration_enabled = instance_opt_in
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
        )
        assert result.intent.collaboration_tracking is expect_tracking


@pytest.mark.parametrize(
    "stop_reason", ["owner-release", "disconnect", "force", "expire", "owner-logout"]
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
    original_tunnel = uuid4()
    with workspace_db() as session:
        guest = User(name="研发验证账号")
        stranger = User(name="未受邀账号")
        session.add_all([guest, stranger])
        session.flush()
        for user, label in ((owner, "owner"), (guest, "guest"), (stranger, "stranger")):
            session.add(
                AuthSession(
                    user_id=user.id,
                    token_hash=_hash_secret(label + "-test-token"),
                    expires_at=utcnow() + timedelta(minutes=10),
                )
            )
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
            guacamole_session_id=str(original_tunnel),
            connection_id=instance.guacamole_connection_id,
            launch_reference=launch_reference,
            connect_event_id=uuid4(),
            ticket_digest="a" * 64,
            browser_session_digest="b" * 64,
        )
        session.add(parent)
        session.add(
            GuacamoleLaunchIntent(
                lease_id=lease.id,
                connection_id=parent.connection_id,
                launch_reference=launch_reference,
                expires_at=utcnow() + timedelta(seconds=45),
                idempotency_key_hash="c" * 64,
                request_fingerprint="d" * 64,
                status=GuacamoleLaunchIntentStatus.CONNECTED,
                collaboration_tracking=True,
            )
        )
        session.commit()
        lease_id, parent_id = lease.id, parent.id

    gateway = GatewayFixture()
    application = create_app()

    def override_db():
        with workspace_db() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[_gateway] = lambda: gateway
    with TestClient(application, base_url="https://testserver") as client:

        def write(path, label, *, payload=None, key=None):
            headers = {"Cookie": f"platform_session={label}-test-token"}
            if key:
                headers["Idempotency-Key"] = key
            return client.post("/api/v1/" + path, json=payload, headers=headers)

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
        overview_path = "/api/v1/me/collaborations"
        read_owner = client.get(
            overview_path, headers={"Cookie": "platform_session=owner-test-token"}
        )
        assert read_owner.json()["collaborations"][0]["state"] == "invited"
        accept = f"collaboration/invitations/{collaboration_id}/accept"
        assert write(accept, "stranger", key="unexpected-accept").status_code == 404
        assert (
            write(accept, "guest", key="original-accept").json()["collaboration"]["writer"]
            == "owner"
        )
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
        replay = write(
            f"{collaboration}/connections",
            "guest",
            payload={"expected_epoch": 1},
            key="original-grant",
        )
        assert replay.json()["handoff_path"] is None
        assert not replay.headers.get_list("set-cookie")

        control = {"target": "guest", "expected_epoch": 1}
        assert (
            write(
                f"{collaboration}/control",
                "guest",
                payload=control,
                key="forbidden-control",
            ).status_code
            == 404
        )
        transfer = write(
            f"{collaboration}/control", "owner", payload=control, key="original-control"
        )
        assert transfer.json()["collaboration"]["writer"] is None
        assert transfer.json()["collaboration"]["state"] == "switching"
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
            guest_session = session.scalar(
                select(AuthSession).where(AuthSession.user_id == guest.id)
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

        if stop_reason == "owner-release":
            closed = write(
                f"{collaboration}/end", "owner", payload={"release": True}, key="original-stop"
            )
            assert closed.json()["collaboration"]["state"] == "stopping"
            pending, terminal = WorkspaceLeaseStatus.IN_USE, WorkspaceLeaseStatus.RELEASED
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
                    expire_due_leases(session, now=utcnow() + timedelta(days=1))
                    terminal = WorkspaceLeaseStatus.EXPIRED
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
        assert client.post(closure_url, json=evidence, headers=auth).json() == {
            "acknowledged": True
        }

    with workspace_db() as session:
        service.reconcile_workspaces(session, limit=10)
        assert session.get(RemoteSession, parent_id).disconnected_at is None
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
        service.reconcile_workspaces(session, limit=10)
        assert session.get(RemoteSession, parent_id).disconnected_at is not None
        if pending == WorkspaceLeaseStatus.RELEASING:
            complete_release(session, lease_id)
        assert session.get(WorkspaceLease, lease_id).status == terminal
        slot = session.get(WorkspaceLeaseSlot, instance.id)
        assert (slot is not None) == (terminal == WorkspaceLeaseStatus.DISCONNECTED)
