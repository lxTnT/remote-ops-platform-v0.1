from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.api.collaboration import _gateway
from app.api.errors import AppError
from app.collaboration.gateway import Snapshot
from app.db.models import (
    RemoteSession,
    User,
    WorkspaceCollaboration,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)


class LocalGateway:
    def __init__(self, unavailable):
        self.commands = []
        self.unavailable = unavailable

    def operation(self, command):
        self.commands.append(command)
        if self.unavailable:
            raise AppError("COLLABORATION_GATEWAY_UNAVAILABLE", "Unavailable", 503)
        return Snapshot(state="active", epoch=1, revision=3, writer="owner")


@pytest.mark.parametrize("unavailable", [False, True])
def test_admin_removal_is_bound_to_current_guest_and_preserves_lease(admin_context, unavailable):
    factory, admin, operator = admin_context
    with factory() as session:
        lease = session.scalars(select(WorkspaceLease)).one()
        guest = User(name="受邀协作者")
        parent = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id=str(uuid4()),
            launch_reference="PRIVATE_LAUNCH",
        )
        session.add_all([guest, parent])
        session.flush()
        collaboration = WorkspaceCollaboration(
            lease_id=lease.id,
            instance_id=lease.workspace_instance_id,
            remote_session_id=parent.id,
            active_parent_id=parent.id,
            launch_reference=parent.launch_reference,
            original_tunnel_id=parent.guacamole_session_id,
            owner_user_id=operator.id,
            owner_auth_session_id=uuid4(),
            guest_user_id=guest.id,
            guest_auth_session_id=uuid4(),
            state="active",
            epoch=1,
            writer="owner",
            invitation_expires_at=utcnow() + timedelta(minutes=3),
            activated_at=utcnow(),
        )
        session.add(collaboration)
        session.commit()
    base = "/api/v1/admin/workspace-leases"
    route = f"{base}/{lease.id}/collaborations/{collaboration.id}/remove-guest"
    gateway = LocalGateway(unavailable)
    with _client(factory, admin=None, operator=operator) as client:
        client.app.dependency_overrides[_gateway] = lambda: gateway
        assert client.post(route).status_code == 403
    with _client(factory, admin=admin) as client:
        client.app.dependency_overrides[_gateway] = lambda: gateway
        page = client.get(base, params={"current_only": True})
        assert page.json()["items"][0]["collaboration_guest"] == {
            "collaboration_id": str(collaboration.id),
            "display_name": guest.name,
        }
        assert "PRIVATE_LAUNCH" not in page.text
        assert str(collaboration.guest_auth_session_id) not in page.text
        stale = route.replace(str(collaboration.id), str(uuid4()))
        assert client.post(stale).status_code in {404, 409}
        assert not gateway.commands
        response = client.post(route)
        assert response.status_code == 200, response.text
        assert response.json() == {"removed": True}
        assert [command.kind for command in gateway.commands] == ["leave"]
        assert gateway.commands[0].actor == "guest"
        assert client.post(route).status_code == 409
        assert len(gateway.commands) == 1
        assert client.get(base).json()["items"][0]["collaboration_guest"] is None
        timeline = client.get(f"{base}/{lease.id}/audit-timeline").json()["items"]
        by_action = {event["action"]: event for event in timeline}
        removal = by_action["COLLABORATION_GUEST_REMOVED"]
        assert removal["actor_name"] == admin.name
        assert removal["subject_name"] == guest.name
        assert "COLLABORATION_LEAVE" not in by_action
    with factory() as session:
        assert session.get(WorkspaceLease, lease.id).status == WorkspaceLeaseStatus.IN_USE
        assert session.get(RemoteSession, parent.id).disconnected_at is None
        assert session.get(WorkspaceCollaboration, collaboration.id).guest_left_at is not None
