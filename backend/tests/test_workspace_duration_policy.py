from datetime import datetime, timedelta

from sqlalchemy import select
from test_workspace_leases import _client, _seed
from test_workspace_leases import workspace_db as workspace_db

from app.db.models import AuditLog

WRITE = "/api/v1/admin/workspace-duration-policy"
READ = "/api/v1/workspace-duration-policy"


def test_role_bound_policy_changes_and_retries(workspace_db):
    operator, admin, environment, _, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator) as client:
        initial = client.get(READ)
        assert initial.headers["cache-control"] == "no-store"
        before = initial.json()
        assert before == dict(
            options_minutes=[30, 60, 120, 240, 480],
            default_request_minutes=240,
            default_renew_minutes=240,
            max_minutes=1440,
            revision=0,
        )
        assert client.put(WRITE, json=before).status_code == 403
    with _client(workspace_db, user=operator, admin=admin) as client:
        edit = dict(
            options_minutes=[60, 30, 120],
            default_request_minutes=60,
            default_renew_minutes=30,
            max_minutes=180,
            revision=0,
        )
        assert client.put(WRITE, json={**edit, "options_minutes": [60, 60]}).status_code == 422
        updated = client.put(WRITE, json=edit)
        assert updated.status_code == 200, updated.text
        assert updated.json() == {**edit, "options_minutes": [30, 60, 120], "revision": 1}
        assert client.put(WRITE, json=edit).json()["error"]["code"] == "DURATION_POLICY_CONFLICT"
        path = f"/api/v1/remote-environments/{environment.id}/leases"
        body = {"idempotency_key": "default-acquire", "reason": "fixture"}
        lease = client.post(path, json=body).json()
        original_end = datetime.fromisoformat(lease["expected_end_at"])
        assert original_end - datetime.fromisoformat(lease["started_at"]) == timedelta(minutes=60)
        renew = f"/api/v1/leases/{lease['id']}/renew"
        relative = {"idempotency_key": "default-renew"}
        new_end = client.post(renew, json=relative).json()["expected_end_at"]
        assert datetime.fromisoformat(new_end) - original_end == timedelta(minutes=30)
        narrower = dict(
            options_minutes=[10, 15],
            default_request_minutes=10,
            default_renew_minutes=15,
            max_minutes=45,
            revision=1,
        )
        assert client.put(WRITE, json=narrower).status_code == 200
        assert client.post(path, json=body).json()["expected_end_at"] == new_end
        assert client.post(renew, json=relative).json()["expected_end_at"] == new_end
        too_long = {"idempotency_key": "too-long", "duration_minutes": 46}
        assert client.post(renew, json=too_long).status_code == 422
        another = {"idempotency_key": "custom-20", "duration_minutes": 20}
        result = client.post(renew, json=another)
        assert result.status_code == 200
        assert datetime.fromisoformat(result.json()["expected_end_at"]) == (
            datetime.fromisoformat(new_end) + timedelta(minutes=20)
        )
    with workspace_db() as db:
        audits = list(
            db.scalars(
                select(AuditLog).where(AuditLog.action == "WORKSPACE_DURATION_POLICY_UPDATED")
            )
        )
        assert len(audits) == 2 and all(row.actor_user_id == admin.id for row in audits)
        assert audits[-1].change_summary["previous"]["max_minutes"] == 180
