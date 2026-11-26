from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import SESSION_COOKIE, _hash_secret
from app.core.config import Settings
from app.db.models import (
    AuditLog,
    AuthSession,
    FeishuSyncSchedule,
    Hospital,
    SyncRun,
    SyncRunStatus,
    User,
    UserIdentityProvider,
    UserRole,
    utcnow,
)
from app.sync.provider import FakeFeishuBaseProvider, FeishuBaseProviderError, FeishuBaseRecordPage
from app.sync.service import FeishuHospitalSyncService, SyncSourceUnavailable

URL = "/api/v1/admin/settings/feishu-sync"


def login(client):
    response = client.post(
        "/api/v1/auth/local/login",
        json={
            "username": "admin",
            "password": "Admin-Password-123!",
        },
    )
    assert response.status_code == 200


def tick(db, provider=None):
    if provider is None:
        provider = FakeFeishuBaseProvider([FeishuBaseRecordPage([], None, False)])
    with Session(db.get_bind()) as worker:
        return FeishuHospitalSyncService(
            worker, provider, settings=Settings(feishu_sync_interval_seconds=7200)
        ).run_due(lambda: False)


def request(client, key):
    response = client.post(URL + "/requests", json={"request_id": str(key)})
    assert response.status_code == 202, response.text
    return response.json()


def test_admin_settings_dynamic_interval_and_original_run_identity(local_context):
    client, db, admin = local_context
    login(client)
    assert tick(db) is None
    old = client.get(URL).json()
    assert old["interval_seconds"] == 7200 and old["revision"] == 0
    assert old["next_run_at"].endswith("Z")
    change = {"interval_seconds": 75, "expected_revision": 0}
    new = client.patch(URL, json=change)
    assert new.status_code == 200
    assert new.json()["revision"] == 1 and new.json()["next_run_at"] < old["next_run_at"]
    assert client.patch(URL, json=change).status_code == 409
    assert client.patch(URL, json={**change, "interval_seconds": 59}).status_code == 422

    first, retry = uuid4(), uuid4()
    queued = request(client, first)
    key = queued["pending_request_id"]
    assert key and queued["latest_run"] is None
    assert request(client, retry)["pending_request_id"] == key
    assert request(client, first)["pending_request_id"] == key
    result = tick(db)
    assert result.run_id == key
    for token in (first, retry):
        done = request(client, token)
        assert done["pending_request_id"] is None
        assert done["latest_run"]["id"] == key
        assert done["latest_run"]["trigger"] == "admin_request"
        assert done["latest_run"]["status"] == "SUCCEEDED"
    assert tick(db) is None
    assert db.scalar(select(func.count()).select_from(SyncRun)) == 1
    logs = db.scalars(select(AuditLog).where(AuditLog.action.like("FEISHU_%"))).all()
    assert sorted(row.action for row in logs) == [
        "FEISHU_HOSPITAL_SYNC",
        "FEISHU_SYNC_INTERVAL_UPDATED",
        "FEISHU_SYNC_REQUESTED",
        "FEISHU_SYNC_REQUESTED",
    ]
    assert all(log.actor_user_id == admin.id for log in logs)


def test_scheduled_dispatch_and_interrupted_owned_batch_are_not_replayed(local_context):
    client, db, _ = local_context
    login(client)
    assert tick(db) is None
    control = db.get(FeishuSyncSchedule, 1)
    control.next_run_at = utcnow() - timedelta(seconds=1)
    db.commit()
    result = tick(db)
    completed = db.get(SyncRun, UUID(result.run_id))
    assert completed.trigger == "scheduled" and completed.status == SyncRunStatus.SUCCEEDED

    # Reconstruct exactly the committed boundary between publishing RUNNING and
    # the external provider call, followed by process loss and a new worker.
    db.refresh(control)
    interrupted = SyncRun(
        id=uuid4(), provider="feishu_base", trigger="admin_request", status=SyncRunStatus.RUNNING
    )
    control.last_run_id = interrupted.id
    control.next_run_at = utcnow() - timedelta(seconds=1)
    db.add(interrupted)
    db.commit()
    merged = uuid4()
    waiting = request(client, merged)
    assert waiting["pending_request_id"] is None
    assert waiting["latest_run"]["status"] == "RUNNING"
    provider = FakeFeishuBaseProvider([])
    assert tick(db, provider) is None and provider.calls == []
    recovered = request(client, merged)
    assert recovered["latest_run"]["status"] == "FAILED"
    assert recovered["latest_run"]["error_code"] == "SYNC_WORKER_INTERRUPTED"
    assert recovered["pending_request_id"] is None and tick(db, provider) is None
    assert db.scalar(select(func.count()).select_from(SyncRun)) == 2


def test_failure_records_terminal_batch_without_replacing_cached_data(local_context):
    class Unavailable(FakeFeishuBaseProvider):
        def list_records(self, page_token=None):
            raise FeishuBaseProviderError("synthetic")

    client, db, _ = local_context
    login(client)
    hospital = Hospital(
        name="Synthetic preserved",
        external_hospital_id="fixture-keep",
        feishu_record_id="source-keep",
    )
    db.add(hospital)
    db.commit()
    key = request(client, uuid4())["pending_request_id"]
    with pytest.raises(SyncSourceUnavailable):
        tick(db, Unavailable([]))
    assert client.get(URL).json()["latest_run"]["id"] == key
    assert client.get(URL).json()["latest_run"]["status"] == "SOURCE_UNAVAILABLE"
    db.refresh(hospital)
    assert hospital.enabled


def test_settings_admin_only(local_context):
    client, db, _ = local_context
    assert client.get(URL).status_code == 401
    user = User(name="Fixture operator", role=UserRole.OPERATOR)
    db.add(user)
    db.flush()
    db.add(
        AuthSession(
            user_id=user.id,
            provider=UserIdentityProvider.LOCAL,
            token_hash=_hash_secret("fixture-cookie"),
            expires_at=utcnow() + timedelta(hours=1),
        )
    )
    db.commit()
    client.cookies.set(SESSION_COOKIE, "fixture-cookie")
    assert client.get(URL).status_code == 403
    assert (
        client.patch(URL, json={"interval_seconds": 360, "expected_revision": 0}).status_code == 403
    )
    assert client.post(URL + "/requests", json={"request_id": str(uuid4())}).status_code == 403
