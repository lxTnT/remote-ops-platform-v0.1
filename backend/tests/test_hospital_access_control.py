from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from test_workspace_leases import _seed
from test_workspace_leases import workspace_db as workspace_db

from app.api.dependencies import get_db
from app.core.config import get_settings
from app.db.models import (
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    Hospital,
    HospitalAccessGrant,
    LdapIdentityState,
    RemoteSession,
    User,
    UserRole,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.main import create_app


def test_control_checks_exact_live_launch_and_current_hospital_access(workspace_db, monkeypatch):
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    monkeypatch.setenv("APP_GUACAMOLE_CONTROL_KEY", "synthetic-scoped-control-key")
    get_settings.cache_clear()
    operator, other, env, instance, _ = _seed(workspace_db)
    try:
        now = utcnow()
        with workspace_db() as db:
            grant = HospitalAccessGrant(user_id=operator.id, hospital_id=env.hospital_id)
            lease = WorkspaceLease(
                user_id=operator.id,
                workspace_instance_id=instance.id,
                remote_environment_id=env.id,
                status=WorkspaceLeaseStatus.DISCONNECTED,
                reason="synthetic reconnect",
                started_at=now - timedelta(minutes=1),
                expected_end_at=now + timedelta(minutes=5),
            )
            db.add_all([grant, lease])
            db.flush()
            intent = GuacamoleLaunchIntent(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid4()}",
                connection_id="synthetic",
                idempotency_key_hash="a" * 64,
                request_fingerprint="b" * 64,
                status=GuacamoleLaunchIntentStatus.PENDING,
                expires_at=now + timedelta(minutes=1),
            )
            db.add(intent)
            db.flush()
            claim = GuacamoleLaunchClaim(
                lease_id=lease.id,
                launch_reference=intent.launch_reference,
                state="COMMITTED",
                operation="INITIAL_REDEEM",
                redeem_attempt_id=uuid4(),
                browser_session_digest="1" * 64,
                claim_expires_at=now + timedelta(seconds=30),
            )
            db.add(claim)
            db.commit()
            ids = lease.id, intent.id, grant.id, claim.id
            body = {
                "lease_id": str(lease.id),
                "launch_reference": intent.launch_reference,
                "browser_session_digest": claim.browser_session_digest,
                "ticket_digest": "3" * 64,
                "authorization_id": str(claim.id),
            }

        app = create_app()

        def session():
            with workspace_db() as db:
                yield db

        app.dependency_overrides[get_db] = session
        client = TestClient(app)
        path = "/api/v1/guacamole/hospital-access-status"
        header = {"X-Guacamole-Control-Key": "synthetic-scoped-control-key"}
        assert client.post(path, json=body).status_code == 401
        assert client.post(
            path, json={**body, "lease_id": str(uuid4())}, headers=header
        ).json() == {
            "enforced": True,
            "permitted": False,
        }
        response = client.post(path, json=body, headers=header)
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {"enforced": True, "permitted": True}
        wrong_browser = {**body, "browser_session_digest": "2" * 64}
        assert client.post(path, json=wrong_browser, headers=header).json()["permitted"] is False
        wrong_claim = {**body, "authorization_id": str(uuid4())}
        assert client.post(path, json=wrong_claim, headers=header).json()["permitted"] is False

        with workspace_db() as db:
            db.get(GuacamoleLaunchIntent, ids[1]).status = GuacamoleLaunchIntentStatus.CONNECTED
            db.get(GuacamoleLaunchClaim, ids[3]).operation = "RECONNECT"
            db.commit()
        assert client.post(path, json=body, headers=header).json()["permitted"] is True

        with workspace_db() as db:
            db.get(GuacamoleLaunchClaim, ids[3]).claim_expires_at = now - timedelta(seconds=1)
            db.commit()
        assert client.post(path, json=body, headers=header).json()["permitted"] is False

        with workspace_db() as db:
            db.get(WorkspaceLease, ids[0]).status = WorkspaceLeaseStatus.IN_USE
            connected = db.get(GuacamoleLaunchIntent, ids[1])
            connected.status = GuacamoleLaunchIntentStatus.CONNECTED
            connected.expires_at = now - timedelta(seconds=1)
            db.get(GuacamoleLaunchClaim, ids[3]).state = "CONSUMED"
            db.add(
                RemoteSession(
                    lease_id=ids[0],
                    guacamole_session_id="synthetic",
                    launch_reference=connected.launch_reference,
                    connected_at=now,
                    browser_session_digest=body["browser_session_digest"],
                ticket_digest=body["ticket_digest"],
                )
            )
            db.commit()
        assert client.post(path, json=body, headers=header).json()["permitted"] is True
        wrong_ticket = {**body, "ticket_digest": "4" * 64}
        assert client.post(path, json=wrong_ticket, headers=header).json()["permitted"] is False

        with workspace_db.begin() as db:
            db.get(Hospital, env.hospital_id).enabled = False
        assert client.post(path, json=body, headers=header).json()["permitted"] is True

        with workspace_db.begin() as db:
            db.add(
                LdapIdentityState(
                    user_id=operator.id,
                    directory_id=str(uuid4()),
                    object_guid=uuid4(),
                    admission_group_guid=uuid4(),
                    login_name="operator@synthetic.invalid",
                )
            )
        assert client.post(path, json=body, headers=header).json()["permitted"] is False

        with workspace_db.begin() as db:
            db.get(User, operator.id).role = UserRole.ADMIN
        assert client.post(path, json=body, headers=header).json()["permitted"] is True

        with workspace_db() as db:
            db.get(User, operator.id).role = UserRole.OPERATOR
            db.get(Hospital, env.hospital_id).enabled = True
            db.delete(db.get(HospitalAccessGrant, ids[2]))
            db.add(HospitalAccessGrant(user_id=other.id, hospital_id=env.hospital_id))
            db.commit()
        assert client.post(path, json=body, headers=header).json()["permitted"] is False
    finally:
        get_settings.cache_clear()
