from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Generator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.workspaces import (
    get_guacamole_provider,
    get_proxmox_provider,
    require_guacamole_event,
)
from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    GuacamoleEventReceipt,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.guacamole import FakeGuacamoleProvider, GuacamoleFailureReason, GuacamoleLaunch
from app.guacamole.service import authorize_launch_claim, commit_launch_claim
from app.main import create_app
from app.proxmox.provider import (
    FakeProxmoxProvider,
    ProxmoxFailureReason,
    ProxmoxVmSnapshot,
)
from app.tasks.guacamole_revoke import run_revoke_once
from app.workspaces.service import complete_release


@pytest.fixture
def guacamole_db(tmp_path) -> Generator[sessionmaker[Session], None, None]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'guacamole.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed(
    factory: sessionmaker[Session],
) -> tuple[User, User, User, RemoteEnvironment, WorkspaceInstance]:
    with factory() as session:
        operator = User(feishu_user_id=f"operator-{uuid.uuid4().hex}", name="脱敏操作员")
        other = User(feishu_user_id=f"other-{uuid.uuid4().hex}", name="脱敏同事")
        admin = User(
            feishu_user_id=f"admin-{uuid.uuid4().hex}", name="脱敏管理员", role=UserRole.ADMIN
        )
        hospital = Hospital(
            external_hospital_id=f"hospital-{uuid.uuid4().hex}",
            feishu_record_id=f"record-{uuid.uuid4().hex}",
            name="脱敏医院",
        )
        session.add_all([operator, other, admin, hospital])
        session.flush()
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="脱敏生产环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(environment)
        session.flush()
        instance = WorkspaceInstance(
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=100,
            vm_name="redacted-workspace",
            guacamole_connection_id="redacted-guac-connection",
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        session.add(instance)
        session.commit()
        return operator, other, admin, environment, instance


def _app(
    factory: sessionmaker[Session],
    *,
    user: User,
    provider: FakeGuacamoleProvider | None = None,
    proxmox_provider: FakeProxmoxProvider | None = None,
    event_authorized: bool = False,
) -> TestClient:
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: user
    application.dependency_overrides[require_admin] = lambda: user
    if provider is not None:
        application.dependency_overrides[get_guacamole_provider] = lambda: provider
    if proxmox_provider is not None:
        application.dependency_overrides[get_proxmox_provider] = lambda: proxmox_provider
    if event_authorized:
        application.dependency_overrides[require_guacamole_event] = lambda: None
    application.state.guacamole_test_factory = factory
    return TestClient(application)


def _acquire(client: TestClient, environment_id: uuid.UUID) -> dict[str, object]:
    response = client.post(
        f"/api/v1/remote-environments/{environment_id}/leases",
        json={"idempotency_key": uuid.uuid4().hex, "reason": "脱敏测试", "duration_minutes": 60},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _launch(client: TestClient, lease_id: str, key: str | None = None):
    response = client.post(
        f"/api/v1/leases/{lease_id}/launch",
        json={"idempotency_key": key or uuid.uuid4().hex},
    )
    if response.status_code == 200:
        payload = response.json()
        factory = getattr(client.app.state, "guacamole_test_factory", None)
        if factory is not None:
            with factory() as session:
                session.add(
                    GuacamoleLaunchClaim(
                        lease_id=uuid.UUID(str(payload["lease_id"])),
                        launch_reference=payload["launch_reference"],
                        redeem_attempt_id=uuid.uuid4(),
                        operation="INITIAL_REDEEM",
                        state="COMMITTED",
                        claim_expires_at=utcnow() + timedelta(minutes=5),
                        browser_session_digest=_V1_BROWSER_SESSION_DIGEST,
                    )
                )
                session.commit()
    return response


def _connect(client: TestClient, launch: dict[str, object], connection_id: str, session_id: str):
    return client.post(
        "/api/v1/guacamole/events/connect",
        json={
            "lease_id": launch["lease_id"],
            "connection_id": connection_id,
            "launch_reference": launch["launch_reference"],
            "guacamole_session_id": session_id,
        },
    )


_V1_TICKET_DIGEST = "a" * 64
_V1_BROWSER_SESSION_DIGEST = "b" * 64


def _v1_event_payload(
    *,
    launch: dict[str, object],
    connection_id: str,
    session_id: str,
    event_type: str,
    event_id: str | None = None,
    disconnect_reason: str | None = None,
) -> dict[str, object]:
    body: dict[str, object] = {
        "event_id": event_id or str(uuid.uuid4()),
        "event_type": event_type,
        "lease_id": str(launch["lease_id"]),
        "connection_id": connection_id,
        "launch_reference": str(launch["launch_reference"]),
        "guacamole_session_id": session_id,
        "ticket_digest": _V1_TICKET_DIGEST,
        "browser_session_digest": _V1_BROWSER_SESSION_DIGEST,
        "canonicalization_version": "v1",
    }
    if event_type == "DISCONNECT":
        body["disconnect_reason"] = disconnect_reason
    body["payload_sha256"] = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return body


def _with_browser_session_digest(
    payload: dict[str, object], value: str | None
) -> dict[str, object]:
    """Return a v1 witness with a changed digest and a valid payload hash."""

    changed = dict(payload)
    changed["browser_session_digest"] = value
    changed.pop("payload_sha256", None)
    changed["payload_sha256"] = hashlib.sha256(
        json.dumps(
            changed,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return changed


def _connect_v1(client: TestClient, launch: dict[str, object], connection_id: str, session_id: str):
    return client.post(
        "/api/v1/guacamole/events/connect",
        json=_v1_event_payload(
            launch=launch,
            connection_id=connection_id,
            session_id=session_id,
            event_type="CONNECT",
        ),
    )


def _disconnect_v1(
    client: TestClient,
    launch: dict[str, object],
    connection_id: str,
    session_id: str,
    *,
    disconnect_reason: str | None,
    event_id: str | None = None,
):
    return client.post(
        "/api/v1/guacamole/events/disconnect",
        json=_v1_event_payload(
            launch=launch,
            connection_id=connection_id,
            session_id=session_id,
            event_type="DISCONNECT",
            event_id=event_id,
            disconnect_reason=disconnect_reason,
        ),
    )


def test_launch_is_pending_and_replays_without_duplicate_provider_call(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    key = uuid.uuid4().hex
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        first = _launch(client, str(lease["id"]), key)
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["status"] == "PENDING"
        assert body["workspace_instance_id"] == str(instance.id)
        assert "remote_session_id" not in body
        assert body["launch_reference"].startswith("remote-launch:")
        second = _launch(client, str(lease["id"]), key)
        assert second.status_code == 200
        assert second.json()["launch_reference"] == body["launch_reference"]
        assert len(provider.calls) == 1

    with guacamole_db() as session:
        assert session.scalar(select(RemoteSession)) is None
        intent = session.scalar(select(GuacamoleLaunchIntent))
        assert intent is not None and intent.status == GuacamoleLaunchIntentStatus.PENDING
        loaded_lease = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded_lease is not None and loaded_lease.status == WorkspaceLeaseStatus.LEASED


def test_connect_event_creates_session_and_marks_in_use(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect(
            client, launch, instance.guacamole_connection_id, "synthetic-event-session"
        )
        assert connected.status_code == 200, connected.text
        assert connected.headers["cache-control"] == "no-store"
        assert connected.headers["x-content-type-options"] == "nosniff"
        assert connected.headers["referrer-policy"] == "no-referrer"
        body = connected.json()
        assert body["status"] == "IN_USE"
        assert body["remote_session_id"]
        replay = _connect(
            client, launch, instance.guacamole_connection_id, "synthetic-event-session"
        )
        assert replay.status_code == 200
        assert replay.json()["remote_session_id"] == body["remote_session_id"]
    with guacamole_db() as session:
        assert len(session.scalars(select(RemoteSession)).all()) == 1


def test_user_disconnect_is_idempotent_and_waits_for_disconnect_witness(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect(
            client, launch, instance.guacamole_connection_id, "user-disconnect-tunnel"
        )
        assert connected.status_code == 200, connected.text

        key = str(uuid.uuid4())
        requested = client.post(
            f"/api/v1/leases/{lease['id']}/disconnect",
            json={"idempotency_key": key},
        )
        assert requested.status_code == 200, requested.text
        assert requested.json()["status"] == "IN_USE"
        assert requested.json()["disconnect_requested_at"] is not None

        replay = client.post(
            f"/api/v1/leases/{lease['id']}/disconnect",
            json={"idempotency_key": key},
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["version"] == requested.json()["version"]

        forbidden_release = client.post(f"/api/v1/leases/{lease['id']}/release")
        assert forbidden_release.status_code == 409
        assert forbidden_release.json()["error"]["code"] == "LEASE_DISCONNECT_REQUIRED"

        with guacamole_db() as session:
            queued = session.scalar(select(GuacamoleRevokeOutbox))
            assert queued is not None and queued.reason == "USER_DISCONNECT"
            session.commit()
            delivered = run_revoke_once(
                session,
                provider,
                settings=Settings(database_url="sqlite:///ignored"),
            )
            assert delivered is not None
            still_in_use = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert still_in_use is not None and still_in_use.status == WorkspaceLeaseStatus.IN_USE

        witnessed = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": lease["id"],
                "guacamole_session_id": "user-disconnect-tunnel",
                "disconnect_reason": "client",
            },
        )
        assert witnessed.status_code == 200, witnessed.text
        assert witnessed.json()["status"] == "DISCONNECTED"
        assert witnessed.json()["disconnect_requested_at"] is None

    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.DISCONNECTED
        assert loaded.disconnect_requested_at is None
        assert loaded.disconnect_request_key_hash is None
        remote = session.scalar(select(RemoteSession))
        assert remote is not None and remote.disconnected_at is not None


def test_in_use_ordinary_release_requires_disconnect_witness(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect(
            client, launch, instance.guacamole_connection_id, "release-guard-tunnel"
        )
        assert connected.status_code == 200
        response = client.post(f"/api/v1/leases/{lease['id']}/release")
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "LEASE_DISCONNECT_REQUIRED"


def test_failed_handoff_without_remote_session_can_start_safe_disconnect_timeout(
    guacamole_db,
) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with guacamole_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(
            # A consumed handoff with no CONNECTED intent models the
            # browser-side failure: it keeps the external fact pending until
            # the bounded no-session path is proven safe.
            GuacamoleLaunchClaim(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                redeem_attempt_id=uuid.uuid4(),
                operation="INITIAL_REDEEM",
                state="CONSUMED",
                claim_expires_at=utcnow() + timedelta(minutes=5),
            )
        )
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.commit()
        lease_id = lease.id

    with _app(
        guacamole_db,
        user=operator,
        provider=provider,
        event_authorized=True,
    ) as client:
        requested = client.post(
            f"/api/v1/leases/{lease_id}/disconnect",
            json={"idempotency_key": "failed-handoff-disconnect"},
        )
        assert requested.status_code == 200, requested.text
        assert requested.json()["disconnect_requested_at"] is not None

    # The user-disconnect revoke may succeed before the timeout elapses.  The
    # later release must still be finalized by the worker's safe-state scan.
    with guacamole_db() as session:
        delivered_early = run_revoke_once(
            session,
            provider,
            settings=Settings(database_url="sqlite:///ignored"),
        )
        assert delivered_early is not None
        still_in_use = session.get(WorkspaceLease, lease_id)
        assert still_in_use is not None and still_in_use.status == WorkspaceLeaseStatus.IN_USE

    with guacamole_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None
        lease.disconnect_requested_at = utcnow() - timedelta(minutes=3)
        session.commit()

    with _app(
        guacamole_db,
        user=operator,
        provider=provider,
        event_authorized=True,
    ) as client:
        released = client.post(f"/api/v1/leases/{lease_id}/release")
        assert released.status_code == 200, released.text
        assert released.json()["status"] == "RELEASED"

    with guacamole_db() as session:
        delivered = run_revoke_once(
            session,
            provider,
            settings=Settings(database_url="sqlite:///ignored"),
        )
        assert delivered is None
        finalized = session.get(WorkspaceLease, lease_id)
        assert finalized is not None
        assert finalized.status == WorkspaceLeaseStatus.RELEASED
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == lease_id,
                AuditLog.action == "LEASE_NO_SESSION_RELEASED",
            )
        )
        assert audit is not None
        assert audit.change_summary["disconnect_witness"] is False


def test_pure_leased_failed_handoff_release_uses_safe_no_session_path(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with guacamole_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleLaunchClaim(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                redeem_attempt_id=uuid.uuid4(),
                operation="INITIAL_REDEEM",
                state="CONSUMED",
                claim_expires_at=utcnow() + timedelta(minutes=5),
            )
        )
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.commit()
        lease_id = lease.id

    with _app(
        guacamole_db,
        user=operator,
        provider=provider,
        event_authorized=True,
    ) as client:
        released = client.post(f"/api/v1/leases/{lease_id}/release")
        assert released.status_code == 200, released.text
        assert released.json()["status"] == "RELEASING"

    with guacamole_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None
        assert lease.disconnect_requested_at is not None
        session.commit()
        delivered = run_revoke_once(
            session,
            provider,
            settings=Settings(database_url="sqlite:///ignored"),
        )
        assert delivered is not None
        lease.disconnect_requested_at = utcnow() - timedelta(minutes=3)
        session.commit()
        assert (
            run_revoke_once(session, provider, settings=Settings(database_url="sqlite:///ignored"))
            is None
        )
        finalized = session.get(WorkspaceLease, lease_id)
        assert finalized is not None and finalized.status == WorkspaceLeaseStatus.RELEASED


def test_no_session_completion_requires_a_successful_revoke(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with guacamole_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
            disconnect_requested_at=utcnow() - timedelta(minutes=3),
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.add(lease)
        session.commit()
        lease_id = lease.id

    with guacamole_db() as session:
        with pytest.raises(AppError) as error:
            complete_release(session, lease_id, without_disconnect_witness=True)
        assert error.value.code == "GUACAMOLE_REVOKE_PENDING"


def test_disconnect_requires_lease_owner_and_rejects_a_second_operation_key(guacamole_db) -> None:
    operator, other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect(client, launch, instance.guacamole_connection_id, "owner-guard-tunnel")
        assert connected.status_code == 200
        first = client.post(
            f"/api/v1/leases/{lease['id']}/disconnect",
            json={"idempotency_key": "disconnect-owner-first"},
        )
        assert first.status_code == 200
        conflict = client.post(
            f"/api/v1/leases/{lease['id']}/disconnect",
            json={"idempotency_key": "disconnect-owner-second"},
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "LEASE_DISCONNECT_IN_PROGRESS"

    with _app(guacamole_db, user=other, provider=provider, event_authorized=True) as other_client:
        forbidden = other_client.post(
            f"/api/v1/leases/{lease['id']}/disconnect",
            json={"idempotency_key": "disconnect-other"},
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "LEASE_FORBIDDEN"


def test_launch_requires_owner_and_fail_closed_when_provider_unavailable(guacamole_db) -> None:
    operator, other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider(
        failures={instance.guacamole_connection_id: GuacamoleFailureReason.TIMEOUT}
    )
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        key = uuid.uuid4().hex
        unavailable = _launch(client, str(lease["id"]), key)
        assert unavailable.status_code == 503
        assert unavailable.json()["error"]["code"] == "GUACAMOLE_UNAVAILABLE"
        new_key = _launch(client, str(lease["id"]), uuid.uuid4().hex)
        assert new_key.status_code == 409
        assert new_key.json()["error"]["code"] == "GUACAMOLE_RETRY_REQUIRED"
        assert len(provider.calls) == 1
        provider.failures.clear()
        retried = _launch(client, str(lease["id"]), key)
        assert retried.status_code == 200, retried.text
        first_reference = retried.json()["launch_reference"]
        assert retried.json()["status"] == "PENDING"
        assert len(provider.calls) == 2
        assert provider.calls[0][2] == provider.calls[1][2] == first_reference
    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.LEASED
        intent = session.scalar(select(GuacamoleLaunchIntent))
        assert intent is not None and intent.status == GuacamoleLaunchIntentStatus.PENDING
        assert intent.attempts == 2
        assert session.scalar(select(RemoteSession)) is None
    with _app(guacamole_db, user=other, provider=FakeGuacamoleProvider()) as client:
        forbidden = _launch(client, str(lease["id"]))
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "LEASE_FORBIDDEN"


def test_same_key_retry_honors_attempt_limit_without_new_reference(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider(
        failures={instance.guacamole_connection_id: GuacamoleFailureReason.TIMEOUT}
    )
    key = uuid.uuid4().hex
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        references: list[str] = []
        for _ in range(3):
            failed = _launch(client, str(lease["id"]), key)
            assert failed.status_code == 503
            with guacamole_db() as session:
                intent = session.scalar(select(GuacamoleLaunchIntent))
                assert intent is not None
                references.append(intent.launch_reference)
        blocked = _launch(client, str(lease["id"]), key)
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "GUACAMOLE_RETRY_LIMIT"
    assert len(provider.calls) == 3
    assert len(set(references)) == 1


def test_same_key_retry_after_expiry_is_rejected_without_provider_call(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider(
        failures={instance.guacamole_connection_id: GuacamoleFailureReason.TIMEOUT}
    )
    key = uuid.uuid4().hex
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        failed = _launch(client, str(lease["id"]), key)
        assert failed.status_code == 503
    with guacamole_db() as session:
        intent = session.scalar(select(GuacamoleLaunchIntent))
        assert intent is not None
        intent.expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        new_key = _launch(client, str(lease["id"]), uuid.uuid4().hex)
        assert new_key.status_code == 409
        assert new_key.json()["error"]["code"] == "GUACAMOLE_LAUNCH_EXPIRED"
        expired = _launch(client, str(lease["id"]), key)
        assert expired.status_code == 409
        assert expired.json()["error"]["code"] == "GUACAMOLE_LAUNCH_EXPIRED"
    assert len(provider.calls) == 1
    with guacamole_db() as session:
        intents = session.scalars(select(GuacamoleLaunchIntent)).all()
        assert len(intents) == 1
        assert intents[0].status == GuacamoleLaunchIntentStatus.EXPIRED


def test_launch_rejects_missing_mapping_without_calling_provider(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
    with guacamole_db() as session:
        item = session.get(WorkspaceInstance, instance.id)
        assert item is not None
        item.guacamole_connection_id = None
        session.commit()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        rejected = _launch(client, str(lease["id"]))
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "GUACAMOLE_NOT_CONFIGURED"
        assert not provider.calls
    with guacamole_db() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "GUACAMOLE_LAUNCH_REJECTED",
                AuditLog.object_id == uuid.UUID(str(lease["id"])),
            )
        )
        assert audit is not None
        assert audit.change_summary == {"error_code": "GUACAMOLE_NOT_CONFIGURED"}


def test_launch_rejects_unexpected_provider_response_fail_closed(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider(
        launches={instance.guacamole_connection_id: GuacamoleLaunch(launch_reference=" ")}
    )
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        rejected = _launch(client, str(lease["id"]))
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "GUACAMOLE_UNAVAILABLE"
    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.LEASED
        assert session.scalar(select(RemoteSession)) is None


def test_launch_rejects_stale_external_status_without_mutating_lease(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(guacamole_db, user=operator) as client:
        lease = _acquire(client, environment.id)
    with guacamole_db() as session:
        item = session.get(WorkspaceInstance, instance.id)
        assert item is not None
        item.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        rejected = _launch(client, str(lease["id"]))
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"
        assert not provider.calls
    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.LEASED
        assert session.scalar(select(GuacamoleLaunchIntent)) is None


@pytest.mark.parametrize(
    "status",
    [
        RemoteEnvironmentStatus.CONFIGURING,
        RemoteEnvironmentStatus.MAINTENANCE,
        RemoteEnvironmentStatus.DISABLED,
    ],
)
def test_inactive_environment_rejects_launch_without_mutating_state(guacamole_db, status) -> None:
    operator, _other, _admin, environment, _instance = _seed(guacamole_db)
    with _app(guacamole_db, user=operator) as client:
        lease = _acquire(client, environment.id)
    with guacamole_db() as session:
        item = session.get(RemoteEnvironment, environment.id)
        assert item is not None
        item.status = status
        session.commit()
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        rejected = _launch(client, str(lease["id"]))
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_ENABLED"
        assert not provider.calls
    with guacamole_db() as session:
        assert session.scalar(select(GuacamoleLaunchIntent)) is None
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.LEASED


def test_connect_event_requires_internal_key_and_writes_redacted_audit(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(guacamole_db, user=operator, provider=FakeGuacamoleProvider()) as client:
        lease = _acquire(client, environment.id)
        payload = {
            "lease_id": lease["id"],
            "connection_id": instance.guacamole_connection_id,
            "launch_reference": "remote-launch:unknown",
            "guacamole_session_id": "synthetic-event-session",
        }
        unauthorized = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert unauthorized.status_code == 401
        assert unauthorized.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"
    with guacamole_db() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "GUACAMOLE_EVENT_AUTH_REJECTED")
        )
        assert audit is not None
        assert audit.change_summary == {"error_code": "REMOTE_EVENT_UNAUTHORIZED"}


def test_connect_event_rejects_after_environment_disabled(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(guacamole_db, user=operator, provider=FakeGuacamoleProvider()) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
    with guacamole_db() as session:
        item = session.get(RemoteEnvironment, environment.id)
        assert item is not None
        item.status = RemoteEnvironmentStatus.MAINTENANCE
        session.commit()
    with _app(guacamole_db, user=operator, event_authorized=True) as client:
        rejected = _connect(client, launch, instance.guacamole_connection_id, "synthetic-session")
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_ENABLED"
    with guacamole_db() as session:
        assert session.scalar(select(RemoteSession)) is None
        intent = session.scalar(select(GuacamoleLaunchIntent))
        assert intent is not None and intent.status == GuacamoleLaunchIntentStatus.PENDING


def test_disconnected_lease_requires_a_fresh_launch_intent(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"]), "reconnect-key").json()
        first = _connect(client, launch, instance.guacamole_connection_id, "session-one")
        assert first.status_code == 200
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={"lease_id": lease["id"], "guacamole_session_id": "session-one"},
        )
        assert disconnected.status_code == 200
        assert disconnected.json()["status"] == "DISCONNECTED"
        stale_retry = _launch(client, str(lease["id"]), "reconnect-key")
        assert stale_retry.status_code == 409
        assert stale_retry.json()["error"]["code"] == "GUACAMOLE_NEW_INTENT_REQUIRED"
        fresh_launch = _launch(client, str(lease["id"]), "reconnect-key-2")
        assert fresh_launch.status_code == 200
        fresh = fresh_launch.json()
        assert fresh["launch_reference"] != launch["launch_reference"]
        stale = _connect(client, launch, instance.guacamole_connection_id, "session-two")
        assert stale.status_code in {401, 409}
        second = _connect(client, fresh, instance.guacamole_connection_id, "session-two")
        assert second.status_code == 200, second.text
        assert second.json()["status"] == "IN_USE"
    with guacamole_db() as session:
        assert len(session.scalars(select(RemoteSession)).all()) == 2


def test_disconnected_stale_snapshot_is_refreshed_before_new_launch(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        first = _launch(client, str(lease["id"]), "stale-reconnect-first").json()
        assert (
            _connect(
                client, first, instance.guacamole_connection_id, "stale-first-session"
            ).status_code
            == 200
        )
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={"lease_id": lease["id"], "guacamole_session_id": "stale-first-session"},
        )
        assert disconnected.status_code == 200

    with guacamole_db() as session:
        item = session.get(WorkspaceInstance, instance.id)
        assert item is not None
        item.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()

    snapshot = ProxmoxVmSnapshot(
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
        name="redacted-refreshed-vm",
        status=ProxmoxStatus.RUNNING,
        uptime_seconds=120,
        cpu_usage=0.1,
        memory_used_bytes=1024,
        memory_max_bytes=2048,
        collected_at=utcnow(),
    )
    proxmox_provider = FakeProxmoxProvider(
        {(instance.proxmox_node, instance.proxmox_vm_id): snapshot}
    )
    with _app(
        guacamole_db,
        user=operator,
        provider=FakeGuacamoleProvider(),
        proxmox_provider=proxmox_provider,
        event_authorized=True,
    ) as client:
        second = _launch(client, str(lease["id"]), "stale-reconnect-second")
        assert second.status_code == 200, second.text

    assert proxmox_provider.calls == [(instance.proxmox_node, instance.proxmox_vm_id)]
    with guacamole_db() as session:
        refreshed = session.get(WorkspaceInstance, instance.id)
        assert refreshed is not None
        # Freshness is anchored to the DB reservation sample, not the
        # provider's independent clock.
        assert refreshed.proxmox_last_synced_at == refreshed.observation_started_at
        loaded_lease = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded_lease is not None and loaded_lease.status == WorkspaceLeaseStatus.DISCONNECTED


def test_disconnected_stale_snapshot_refresh_failure_fails_closed(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        first = _launch(client, str(lease["id"]), "failed-reconnect-first").json()
        assert (
            _connect(
                client, first, instance.guacamole_connection_id, "failed-first-session"
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/guacamole/events/disconnect",
                json={"lease_id": lease["id"], "guacamole_session_id": "failed-first-session"},
            ).status_code
            == 200
        )

    with guacamole_db() as session:
        item = session.get(WorkspaceInstance, instance.id)
        assert item is not None
        item.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()

    proxmox_provider = FakeProxmoxProvider(
        failures={
            (instance.proxmox_node, instance.proxmox_vm_id): ProxmoxFailureReason.TIMEOUT,
        }
    )
    with _app(
        guacamole_db,
        user=operator,
        provider=FakeGuacamoleProvider(),
        proxmox_provider=proxmox_provider,
        event_authorized=True,
    ) as client:
        rejected = _launch(client, str(lease["id"]), "failed-reconnect-second")
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"

    with guacamole_db() as session:
        assert proxmox_provider.calls == [(instance.proxmox_node, instance.proxmox_vm_id)]
        intents = session.scalars(select(GuacamoleLaunchIntent)).all()
        assert len(intents) == 1
        loaded_lease = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded_lease is not None and loaded_lease.status == WorkspaceLeaseStatus.DISCONNECTED


def test_disconnected_lease_accepts_a_fresh_initial_redeem(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    proxmox_provider = FakeProxmoxProvider()
    with _app(
        guacamole_db,
        user=operator,
        provider=provider,
        proxmox_provider=proxmox_provider,
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        first = _launch(client, str(lease["id"]), "fresh-reconnect-first").json()
        assert (
            _connect(
                client, first, instance.guacamole_connection_id, "fresh-first-session"
            ).status_code
            == 200
        )
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={"lease_id": lease["id"], "guacamole_session_id": "fresh-first-session"},
        )
        assert disconnected.status_code == 200
        assert disconnected.json()["status"] == "DISCONNECTED"

        second_response = client.post(
            f"/api/v1/leases/{lease['id']}/launch",
            json={"idempotency_key": "fresh-reconnect-second"},
        )
        assert second_response.status_code == 200, second_response.text
        second = second_response.json()
        assert second["launch_reference"] != first["launch_reference"]
        assert proxmox_provider.calls == []

        with guacamole_db() as session:
            with pytest.raises(AppError) as stale_authorization:
                authorize_launch_claim(
                    session,
                    lease_id=uuid.UUID(str(lease["id"])),
                    launch_reference=str(first["launch_reference"]),
                    redeem_attempt_id=uuid.uuid4(),
                    operation="INITIAL_REDEEM",
                )
            assert stale_authorization.value.status_code == 409
            authorization = authorize_launch_claim(
                session,
                lease_id=uuid.UUID(str(lease["id"])),
                launch_reference=str(second["launch_reference"]),
                redeem_attempt_id=uuid.uuid4(),
                operation="INITIAL_REDEEM",
            )
            commit_launch_claim(
                session,
                authorization_id=authorization.claim.id,
                lease_id=uuid.UUID(str(lease["id"])),
                launch_reference=str(second["launch_reference"]),
                browser_session_digest="fresh-second-browser-digest",
            )

        connected = _connect(
            client, second, instance.guacamole_connection_id, "fresh-second-session"
        )
        assert connected.status_code == 200, connected.text
        assert connected.json()["status"] == "IN_USE"


def test_reconnect_claim_cannot_reuse_old_tunnel_id(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"]), "reconnect-old-id").json()
        first = _connect(client, launch, instance.guacamole_connection_id, "old-tunnel")
        assert first.status_code == 200
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={"lease_id": lease["id"], "guacamole_session_id": "old-tunnel"},
        )
        assert disconnected.status_code == 200

        reconnect_attempt = uuid.uuid4()
        with guacamole_db() as session:
            authorization = authorize_launch_claim(
                session,
                lease_id=uuid.UUID(str(lease["id"])),
                launch_reference=str(launch["launch_reference"]),
                redeem_attempt_id=reconnect_attempt,
                operation="RECONNECT",
            )
            commit_launch_claim(
                session,
                authorization_id=authorization.claim.id,
                lease_id=uuid.UUID(str(lease["id"])),
                launch_reference=str(launch["launch_reference"]),
                browser_session_digest="reconnect-session-digest",
            )

        rejected = _connect(client, launch, instance.guacamole_connection_id, "old-tunnel")
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "GUACAMOLE_SESSION_CONFLICT"

    with guacamole_db() as session:
        claims = session.scalars(select(GuacamoleLaunchClaim)).all()
        reconnect_claim = next(item for item in claims if item.operation == "RECONNECT")
        assert reconnect_claim.state == "CANCELLED"
        assert len(session.scalars(select(RemoteSession)).all()) == 1


def test_v1_event_receipts_replay_and_force_release(guacamole_db) -> None:
    operator, _other, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connect_payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="synthetic-session-to-disconnect",
            event_type="CONNECT",
        )
        connected = client.post("/api/v1/guacamole/events/connect", json=connect_payload)
        assert connected.status_code == 200, connected.text
        assert connected.json()["replayed"] is False
        with guacamole_db() as session:
            lease_before = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert lease_before is not None
            connect_replay_snapshot = {
                "lease_version": lease_before.version,
                "session_count": len(session.scalars(select(RemoteSession)).all()),
                "receipt_count": len(session.scalars(select(GuacamoleEventReceipt)).all()),
                "audit_count": len(session.scalars(select(AuditLog)).all()),
                "revoke_count": len(session.scalars(select(GuacamoleRevokeOutbox)).all()),
                "slot_count": len(session.scalars(select(WorkspaceLeaseSlot)).all()),
                "instance_status": session.get(WorkspaceInstance, instance.id).status,
            }
        connect_replay = client.post("/api/v1/guacamole/events/connect", json=connect_payload)
        assert connect_replay.status_code == 200, connect_replay.text
        assert connect_replay.json()["replayed"] is True
        with guacamole_db() as session:
            lease_after = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert lease_after is not None
            assert lease_after.version == connect_replay_snapshot["lease_version"]
            assert (
                len(session.scalars(select(RemoteSession)).all())
                == connect_replay_snapshot["session_count"]
            )
            assert (
                len(session.scalars(select(GuacamoleEventReceipt)).all())
                == (connect_replay_snapshot["receipt_count"])
            )
            assert (
                len(session.scalars(select(AuditLog)).all())
                == connect_replay_snapshot["audit_count"]
            )
            assert (
                len(session.scalars(select(GuacamoleRevokeOutbox)).all())
                == (connect_replay_snapshot["revoke_count"])
            )
            assert (
                len(session.scalars(select(WorkspaceLeaseSlot)).all())
                == (connect_replay_snapshot["slot_count"])
            )
            instance_after = session.get(WorkspaceInstance, instance.id)
            assert instance_after is not None
            assert instance_after.status == connect_replay_snapshot["instance_status"]
    with _app(guacamole_db, user=admin, provider=provider, event_authorized=True) as admin_client:
        releasing = admin_client.post(
            f"/api/v1/leases/{lease['id']}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"
        # The v1 disconnect contract is fail-closed while the current-generation
        # revoke is still pending.  Drive the synthetic worker before delivering
        # the disconnect witness so this remains a genuine happy-path assertion.
        with guacamole_db() as session:
            delivered = run_revoke_once(
                session,
                FakeGuacamoleProvider(),
                settings=Settings(database_url="sqlite:///ignored"),
            )
            assert delivered is not None
        disconnect_payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="synthetic-session-to-disconnect",
            event_type="DISCONNECT",
            disconnect_reason="network",
        )
        disconnected = admin_client.post(
            "/api/v1/guacamole/events/disconnect", json=disconnect_payload
        )
        assert disconnected.status_code == 200, disconnected.text
        assert disconnected.headers["cache-control"] == "no-store"
        assert disconnected.json()["status"] == "FORCE_RELEASED"
        with guacamole_db() as session:
            # The worker is idempotent after the current-generation revoke has
            # already been delivered above.
            assert (
                run_revoke_once(
                    session,
                    FakeGuacamoleProvider(),
                    settings=Settings(database_url="sqlite:///ignored"),
                )
                is None
            )
        with guacamole_db() as session:
            lease_before = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert lease_before is not None
            disconnect_replay_snapshot = {
                "lease_version": lease_before.version,
                "session_count": len(session.scalars(select(RemoteSession)).all()),
                "receipt_count": len(session.scalars(select(GuacamoleEventReceipt)).all()),
                "audit_count": len(session.scalars(select(AuditLog)).all()),
                "revoke_count": len(session.scalars(select(GuacamoleRevokeOutbox)).all()),
                "slot_count": len(session.scalars(select(WorkspaceLeaseSlot)).all()),
                "instance_status": session.get(WorkspaceInstance, instance.id).status,
            }
        replay = admin_client.post("/api/v1/guacamole/events/disconnect", json=disconnect_payload)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        with guacamole_db() as session:
            lease_after = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert lease_after is not None
            assert lease_after.version == disconnect_replay_snapshot["lease_version"]
            assert (
                len(session.scalars(select(RemoteSession)).all())
                == disconnect_replay_snapshot["session_count"]
            )
            assert (
                len(session.scalars(select(GuacamoleEventReceipt)).all())
                == (disconnect_replay_snapshot["receipt_count"])
            )
            assert (
                len(session.scalars(select(AuditLog)).all())
                == disconnect_replay_snapshot["audit_count"]
            )
            assert (
                len(session.scalars(select(GuacamoleRevokeOutbox)).all())
                == (disconnect_replay_snapshot["revoke_count"])
            )
            assert (
                len(session.scalars(select(WorkspaceLeaseSlot)).all())
                == (disconnect_replay_snapshot["slot_count"])
            )
            instance_after = session.get(WorkspaceInstance, instance.id)
            assert instance_after is not None
            assert instance_after.status == disconnect_replay_snapshot["instance_status"]
    with guacamole_db() as session:
        remote_session = session.scalar(select(RemoteSession))
        assert remote_session is not None and remote_session.disconnect_reason == "network"
        loaded_lease = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert (
            loaded_lease is not None and loaded_lease.status == WorkspaceLeaseStatus.FORCE_RELEASED
        )
        actions = session.scalars(select(AuditLog.action)).all()
        assert "GUACAMOLE_SESSION_DISCONNECTED" in actions
        receipts = session.scalars(
            select(GuacamoleEventReceipt).order_by(GuacamoleEventReceipt.event_type)
        ).all()
        assert [(item.event_type, item.status, item.result_code) for item in receipts] == [
            ("CONNECT", "COMMITTED", "GUACAMOLE_CONNECT_RECORDED"),
            ("DISCONNECT", "COMMITTED", "GUACAMOLE_DISCONNECT_RECORDED"),
        ]


def test_v1_fresh_replay_rejects_legacy_session_identity_without_business_side_effects(
    guacamole_db,
) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        legacy = _connect(client, launch, instance.guacamole_connection_id, "legacy-replay")
        assert legacy.status_code == 200, legacy.text

        with guacamole_db() as session:
            claim = session.scalar(select(GuacamoleLaunchClaim))
            assert claim is not None
            claim.state = "CANCELLED"
            session.commit()
            lease_before = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert lease_before is not None
            actions_before = Counter(session.scalars(select(AuditLog.action)).all())
            snapshot = {
                "lease_version": lease_before.version,
                "session_count": len(session.scalars(select(RemoteSession)).all()),
                "receipt_count": len(session.scalars(select(GuacamoleEventReceipt)).all()),
                "claim_state": claim.state,
                "intent_status": session.scalar(select(GuacamoleLaunchIntent)).status,
            }

        payload = _with_browser_session_digest(
            _v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="legacy-replay",
                event_type="CONNECT",
            ),
            "c" * 64,
        )
        rejected = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert rejected.status_code == 401, rejected.text
        assert rejected.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"

        with guacamole_db() as session:
            lease_after = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert lease_after is not None
            assert lease_after.version == snapshot["lease_version"]
            assert len(session.scalars(select(RemoteSession)).all()) == snapshot["session_count"]
            assert (
                len(session.scalars(select(GuacamoleEventReceipt)).all())
                == snapshot["receipt_count"]
            )
            claim_after = session.scalar(select(GuacamoleLaunchClaim))
            assert claim_after is not None and claim_after.state == snapshot["claim_state"]
            intent_after = session.scalar(select(GuacamoleLaunchIntent))
            assert intent_after is not None and intent_after.status == snapshot["intent_status"]
            actions_after = Counter(session.scalars(select(AuditLog.action)).all())
            assert actions_after["GUACAMOLE_CONNECT_EVENT_REJECTED"] == (
                actions_before["GUACAMOLE_CONNECT_EVENT_REJECTED"] + 1
            )
            assert (
                actions_after["GUACAMOLE_CONNECT_EVENT_REPLAYED"]
                == actions_before["GUACAMOLE_CONNECT_EVENT_REPLAYED"]
            )
            assert (
                actions_after["GUACAMOLE_CONNECT_EVENT_RECORDED"]
                == actions_before["GUACAMOLE_CONNECT_EVENT_RECORDED"]
            )
            assert sum(actions_after.values()) == sum(actions_before.values()) + 1


def test_v1_connect_rejects_claim_browser_session_digest_mismatch(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        payload = _with_browser_session_digest(
            _v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="digest-mismatch-connect",
                event_type="CONNECT",
            ),
            "c" * 64,
        )
        rejected = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert rejected.status_code == 401, rejected.text
        assert rejected.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"

    with guacamole_db() as session:
        assert session.scalar(select(RemoteSession)) is None
        assert session.scalar(select(GuacamoleEventReceipt)) is None


def test_v1_connect_rejects_historical_claim_without_browser_session_digest(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        with guacamole_db() as session:
            claim = session.scalar(select(GuacamoleLaunchClaim))
            assert claim is not None
            claim.browser_session_digest = None
            session.commit()
        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="missing-digest-connect",
            event_type="CONNECT",
        )
        rejected = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert rejected.status_code == 401, rejected.text
        assert rejected.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"

    with guacamole_db() as session:
        assert session.scalar(select(RemoteSession)) is None
        assert session.scalar(select(GuacamoleEventReceipt)) is None


def test_v1_disconnect_rejects_claim_browser_session_digest_mismatch(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect_v1(
            client, launch, instance.guacamole_connection_id, "digest-mismatch-disconnect"
        )
        assert connected.status_code == 200, connected.text
        payload = _with_browser_session_digest(
            _v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="digest-mismatch-disconnect",
                event_type="DISCONNECT",
                disconnect_reason="network",
            ),
            "c" * 64,
        )
        rejected = client.post("/api/v1/guacamole/events/disconnect", json=payload)
        assert rejected.status_code == 401, rejected.text
        assert rejected.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"

    with guacamole_db() as session:
        remote = session.scalar(select(RemoteSession))
        assert remote is not None and remote.disconnected_at is None
        assert (
            session.scalar(
                select(GuacamoleEventReceipt).where(
                    GuacamoleEventReceipt.event_type == "DISCONNECT"
                )
            )
            is None
        )


def test_v1_delayed_disconnect_rejects_claim_browser_session_digest_mismatch(
    guacamole_db,
) -> None:
    operator, _other, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(
        guacamole_db,
        user=operator,
        provider=provider,
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()

    with _app(
        guacamole_db,
        user=admin,
        provider=provider,
        event_authorized=True,
    ) as admin_client:
        releasing = admin_client.post(
            f"/api/v1/leases/{lease['id']}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 200, releasing.text
        with guacamole_db() as session:
            assert (
                run_revoke_once(
                    session,
                    FakeGuacamoleProvider(),
                    settings=Settings(database_url="sqlite:///ignored"),
                )
                is not None
            )
        payload = _with_browser_session_digest(
            _v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="digest-mismatch-delayed-disconnect",
                event_type="DISCONNECT",
                disconnect_reason="network",
            ),
            "c" * 64,
        )
        rejected = admin_client.post("/api/v1/guacamole/events/disconnect", json=payload)
        assert rejected.status_code == 401, rejected.text
        assert rejected.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"

    with guacamole_db() as session:
        assert session.scalar(select(RemoteSession)) is None
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.RELEASING


def test_v1_releasing_disconnect_requires_locked_current_revoke(guacamole_db) -> None:
    operator, _other, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(
        guacamole_db,
        user=operator,
        provider=provider,
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect_v1(
            client, launch, instance.guacamole_connection_id, "missing-current-revoke"
        )
        assert connected.status_code == 200, connected.text

    with _app(
        guacamole_db,
        user=admin,
        provider=provider,
        event_authorized=True,
    ) as admin_client:
        releasing = admin_client.post(
            f"/api/v1/leases/{lease['id']}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 200, releasing.text
        with guacamole_db() as session:
            assert session.scalar(select(GuacamoleRevokeOutbox)) is not None
            session.execute(
                delete(GuacamoleRevokeOutbox).where(
                    GuacamoleRevokeOutbox.lease_id == uuid.UUID(str(lease["id"]))
                )
            )
            session.commit()
        rejected = admin_client.post(
            "/api/v1/guacamole/events/disconnect",
            json=_v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="missing-current-revoke",
                event_type="DISCONNECT",
                disconnect_reason="network",
            ),
        )
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["error"]["code"] == "GUACAMOLE_REVOKE_PENDING"

    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.RELEASING
        remote = session.scalar(select(RemoteSession))
        assert remote is not None and remote.disconnected_at is None


def test_legacy_active_identity_blocks_release_without_side_effect(guacamole_db) -> None:
    operator, _other, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect(
            client, launch, instance.guacamole_connection_id, "legacy-session-blocked"
        )
        assert connected.status_code == 200, connected.text
    with _app(guacamole_db, user=admin, provider=provider, event_authorized=True) as admin_client:
        for _attempt in range(2):
            blocked = admin_client.post(
                f"/api/v1/leases/{lease['id']}/force-release",
                json={"reason": "脱敏强制释放验证", "confirmed": True},
            )
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["error"]["code"] == "LEGACY_ACTIVE_IDENTITY_BLOCKER"
    with guacamole_db() as session:
        loaded_lease = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded_lease is not None and loaded_lease.status == WorkspaceLeaseStatus.IN_USE
        assert session.scalar(select(GuacamoleRevokeOutbox)) is None
        remote_session = session.scalar(select(RemoteSession))
        assert remote_session is not None
        assert remote_session.disconnected_at is None
        assert remote_session.connect_event_id is None
        assert remote_session.ticket_digest is None
        assert remote_session.browser_session_digest is None


def test_expired_active_rdp_is_revoked_and_finishes_as_expired(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    gateway = FakeGuacamoleProvider()
    proxmox = FakeProxmoxProvider()
    with _app(
        guacamole_db,
        user=operator,
        provider=gateway,
        proxmox_provider=proxmox,
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"]), "expiry-active-launch").json()
        connected = _connect_v1(
            client, launch, instance.guacamole_connection_id, "expiry-active-session"
        )
        assert connected.status_code == 200, connected.text

        with guacamole_db() as session:
            stored = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert stored is not None
            stored.started_at = utcnow() - timedelta(hours=2)
            stored.expected_end_at = utcnow() - timedelta(seconds=1)
            session.commit()

        from app.tasks.guacamole_revoke import run_worker_iteration

        with guacamole_db() as session:
            run_worker_iteration(
                session,
                gateway,
                settings=Settings(database_url="sqlite:///ignored"),
                proxmox_provider=proxmox,
            )
            pending = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING

        disconnected = _disconnect_v1(
            client,
            launch,
            instance.guacamole_connection_id,
            "expiry-active-session",
            disconnect_reason="timeout",
        )
        assert disconnected.status_code == 200, disconnected.text
        assert disconnected.json()["status"] == "EXPIRED"

    with guacamole_db() as session:
        closed = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert closed is not None and closed.status == WorkspaceLeaseStatus.EXPIRED
        member = session.get(WorkspaceInstance, instance.id)
        assert member is not None and member.status == WorkspaceInstanceStatus.AVAILABLE
        revoke = session.scalar(
            select(GuacamoleRevokeOutbox).where(
                GuacamoleRevokeOutbox.lease_id == uuid.UUID(str(lease["id"]))
            )
        )
        assert revoke is not None and revoke.status == "SUCCEEDED"


@pytest.mark.parametrize("iteration", range(20))
def test_reconnect_cleanup_dead_letter_does_not_block_current_release(
    guacamole_db, iteration: int
) -> None:
    """The company sequence must not leave the lease permanently RELEASING."""

    assert iteration >= 0
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        first = _launch(client, str(lease["id"])).json()
        assert (
            _connect(client, first, instance.guacamole_connection_id, "reconnect-old").status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/leases/{lease['id']}/disconnect",
                json={"idempotency_key": "disconnect-old"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/guacamole/events/disconnect",
                json={"lease_id": lease["id"], "guacamole_session_id": "reconnect-old"},
            ).status_code
            == 200
        )

        provider.failures[str(first["launch_reference"])] = GuacamoleFailureReason.CONFLICT
        with guacamole_db() as session:
            run_revoke_once(
                session,
                provider,
                settings=Settings(database_url="sqlite:///ignored"),
            )
            failed = session.scalar(
                select(GuacamoleRevokeOutbox).where(
                    GuacamoleRevokeOutbox.launch_reference == str(first["launch_reference"])
                )
            )
            assert failed is not None and failed.status == "DEAD_LETTER"
            session.rollback()

        second = _launch(client, str(lease["id"]), "reconnect-new").json()
        assert second["launch_reference"] != first["launch_reference"]
        assert (
            _connect(client, second, instance.guacamole_connection_id, "reconnect-new").status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/guacamole/events/disconnect",
                json={"lease_id": lease["id"], "guacamole_session_id": "reconnect-new"},
            ).status_code
            == 200
        )
        provider.failures.pop(str(first["launch_reference"]), None)
        released = client.post(f"/api/v1/leases/{lease['id']}/release")
        assert released.status_code == 200
        assert released.json()["status"] == "RELEASING"

        for _ in range(20):
            with guacamole_db() as session:
                delivered = run_revoke_once(
                    session,
                    provider,
                    settings=Settings(database_url="sqlite:///ignored"),
                )
            if delivered is None:
                break

    with guacamole_db() as session:
        completed = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert completed is not None and completed.status == WorkspaceLeaseStatus.RELEASED
        released_instance = session.get(WorkspaceInstance, instance.id)
        assert released_instance is not None
        assert released_instance.status == WorkspaceInstanceStatus.AVAILABLE
        assert session.get(WorkspaceLeaseSlot, instance.id) is None
        rows = session.scalars(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.lease_id == completed.id)
        ).all()
        historical = next(row for row in rows if row.launch_reference == first["launch_reference"])
        current = next(row for row in rows if row.launch_reference == second["launch_reference"])
        assert historical.status == "DEAD_LETTER"
        assert historical.required_for_release is False
        assert current.status == "SUCCEEDED"
        assert current.required_for_release is True


@pytest.mark.parametrize("disconnect_first", [True, False])
def test_force_release_completes_only_after_revoke_and_disconnect(
    guacamole_db, disconnect_first: bool
) -> None:
    _operator, _other, admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=admin, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect_v1(client, launch, instance.guacamole_connection_id, "force-tunnel")
        assert connected.status_code == 200
        releasing = client.post(
            f"/api/v1/leases/{lease['id']}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"

        def disconnect() -> object:
            return _disconnect_v1(
                client,
                launch,
                instance.guacamole_connection_id,
                "force-tunnel",
                disconnect_reason="server",
            )

        if disconnect_first:
            rejected = disconnect()
            assert rejected.status_code == 409
            assert rejected.json()["error"]["code"] == "GUACAMOLE_REVOKE_PENDING"
            with guacamole_db() as session:
                pending = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
                assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING

        with guacamole_db() as session:
            run_revoke_once(
                session,
                FakeGuacamoleProvider(),
                settings=Settings(database_url="sqlite:///ignored"),
            )

        if not disconnect_first:
            with guacamole_db() as session:
                pending = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
                assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING
            accepted = disconnect()
            assert accepted.status_code == 200, accepted.text
        else:
            accepted = disconnect()
            assert accepted.status_code == 200, accepted.text

    with guacamole_db() as session:
        completed = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert completed is not None
        assert completed.status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert completed.released_at is not None
        assert session.get(WorkspaceLeaseSlot, instance.id) is None


def test_force_release_waits_for_delayed_disconnect_after_committed_handoff(
    guacamole_db,
) -> None:
    _operator, _other, admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=admin, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"]), "delayed-connect").json()
        with guacamole_db() as session:
            intent = session.scalar(
                select(GuacamoleLaunchIntent).where(
                    GuacamoleLaunchIntent.lease_id == uuid.UUID(str(lease["id"])),
                    GuacamoleLaunchIntent.launch_reference == str(launch["launch_reference"]),
                )
            )
            assert intent is not None
            session.add(
                GuacamoleLaunchClaim(
                    lease_id=uuid.UUID(str(lease["id"])),
                    launch_reference=str(launch["launch_reference"]),
                    redeem_attempt_id=uuid.uuid4(),
                    operation="INITIAL_REDEEM",
                    state="COMMITTED",
                    claim_expires_at=utcnow() + timedelta(minutes=5),
                    browser_session_digest="delayed-connect-session-digest",
                )
            )
            session.commit()

        releasing = client.post(
            f"/api/v1/leases/{lease['id']}/force-release",
            json={"reason": "脱敏延迟事件验证", "confirmed": True},
        )
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"

        with guacamole_db() as session:
            run_revoke_once(
                session,
                FakeGuacamoleProvider(),
                settings=Settings(database_url="sqlite:///ignored"),
            )
            pending = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING
            assert session.get(WorkspaceLeaseSlot, instance.id) is not None

        connected = _connect(
            client,
            launch,
            instance.guacamole_connection_id,
            "delayed-connect-tunnel",
        )
        assert connected.status_code == 200, connected.text
        assert connected.json()["status"] == "RELEASING"

        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": lease["id"],
                "guacamole_session_id": "delayed-connect-tunnel",
                "disconnect_reason": "server",
            },
        )
        assert disconnected.status_code == 200
        assert disconnected.json()["status"] == "FORCE_RELEASED"

    with guacamole_db() as session:
        closed = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert closed is not None and closed.status == WorkspaceLeaseStatus.FORCE_RELEASED
        witness = session.scalar(
            select(RemoteSession).where(
                RemoteSession.guacamole_session_id == "delayed-connect-tunnel"
            )
        )
        assert witness is not None and witness.disconnected_at is not None


@pytest.mark.parametrize("disconnect_before_connect", [True, False])
def test_user_release_waits_for_delayed_connect_and_disconnect(
    guacamole_db, disconnect_before_connect: bool
) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"]), "user-delayed-connect").json()
        with guacamole_db() as session:
            session.add(
                GuacamoleLaunchClaim(
                    lease_id=uuid.UUID(str(lease["id"])),
                    launch_reference=str(launch["launch_reference"]),
                    redeem_attempt_id=uuid.uuid4(),
                    operation="INITIAL_REDEEM",
                    state="COMMITTED",
                    claim_expires_at=utcnow() + timedelta(minutes=5),
                    browser_session_digest="user-delayed-session-digest",
                )
            )
            session.commit()

        releasing = client.post(f"/api/v1/leases/{lease['id']}/release")
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"
        with guacamole_db() as session:
            assert session.get(WorkspaceLeaseSlot, instance.id) is not None
        with guacamole_db() as session:
            run_revoke_once(
                session,
                FakeGuacamoleProvider(),
                settings=Settings(database_url="sqlite:///ignored"),
            )
            pending = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING

        if disconnect_before_connect:
            disconnected = client.post(
                "/api/v1/guacamole/events/disconnect",
                json={
                    "lease_id": lease["id"],
                    "guacamole_session_id": "user-delayed-tunnel",
                },
            )
            assert disconnected.status_code == 200
            assert disconnected.json()["status"] == "RELEASED"
            late_connect = _connect(
                client,
                launch,
                instance.guacamole_connection_id,
                "user-delayed-tunnel",
            )
            assert late_connect.status_code == 401
            assert late_connect.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"
            return

        connected = _connect(
            client,
            launch,
            instance.guacamole_connection_id,
            "user-delayed-tunnel",
        )
        assert connected.status_code == 200
        assert connected.json()["status"] == "RELEASING"
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": lease["id"],
                "guacamole_session_id": "user-delayed-tunnel",
            },
        )
        assert disconnected.status_code == 200
        assert disconnected.json()["status"] == "RELEASED"


def test_disconnect_unknown_session_does_not_mutate_lease(guacamole_db) -> None:
    operator, _other, _admin, environment, _instance = _seed(guacamole_db)
    with _app(guacamole_db, user=operator, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        response = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={"lease_id": lease["id"], "guacamole_session_id": "unknown-session"},
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "REMOTE_SESSION_NOT_FOUND"
    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None and loaded.status == WorkspaceLeaseStatus.LEASED


def test_disconnect_then_release_completes_releasing_lease(guacamole_db) -> None:
    operator, _other, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = _connect_v1(
            client, launch, instance.guacamole_connection_id, "synthetic-session-to-disconnect"
        )
        assert connected.status_code == 200, connected.text
    with _app(guacamole_db, user=admin, provider=provider, event_authorized=True) as admin_client:
        releasing = admin_client.post(
            f"/api/v1/leases/{lease['id']}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"
        disconnect_payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="synthetic-session-to-disconnect",
            event_type="DISCONNECT",
            disconnect_reason="network",
        )
        disconnected = admin_client.post(
            "/api/v1/guacamole/events/disconnect",
            json=disconnect_payload,
        )
        assert disconnected.status_code == 409, disconnected.text
        assert disconnected.json()["error"]["code"] == "GUACAMOLE_REVOKE_PENDING"
        event_id = uuid.UUID(str(disconnect_payload["event_id"]))
        with guacamole_db() as session:
            assert session.get(GuacamoleEventReceipt, event_id) is None
            assert session.scalar(select(RemoteSession)).disconnected_at is None
            assert (
                session.get(WorkspaceLease, uuid.UUID(str(lease["id"]))).status
                == WorkspaceLeaseStatus.RELEASING
            )
            assert (
                session.get(WorkspaceInstance, instance.id).status
                == WorkspaceInstanceStatus.RELEASING
            )
            assert (
                "GUACAMOLE_SESSION_DISCONNECTED"
                not in session.scalars(select(AuditLog.action)).all()
            )
        with guacamole_db() as session:
            run_revoke_once(
                session,
                FakeGuacamoleProvider(),
                settings=Settings(database_url="sqlite:///ignored"),
            )
            current = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
            revokes = session.scalars(
                select(GuacamoleRevokeOutbox).where(
                    GuacamoleRevokeOutbox.lease_id == current.id,
                    GuacamoleRevokeOutbox.required_for_release.is_(True),
                    GuacamoleRevokeOutbox.release_generation == current.release_generation,
                )
            ).all()
            assert revokes and all(row.status == "SUCCEEDED" for row in revokes)
        replay = admin_client.post(
            "/api/v1/guacamole/events/disconnect",
            json=disconnect_payload,
        )
        assert replay.status_code == 200
        assert replay.headers["cache-control"] == "no-store"
        assert replay.json()["status"] == "FORCE_RELEASED"

        def receipt_state():
            with guacamole_db() as check:
                receipt = check.get(GuacamoleEventReceipt, event_id)
                witness = check.scalar(select(RemoteSession))
                assert receipt is not None and witness.disconnected_at is not None
                audits = list(check.scalars(select(AuditLog.action))).count(
                    "GUACAMOLE_SESSION_DISCONNECTED"
                )
                return (
                    receipt.event_id,
                    receipt.remote_session_id,
                    receipt.accepted_release_generation,
                    witness.id,
                    witness.disconnect_event_id,
                    witness.disconnected_at,
                    audits,
                    len(list(check.scalars(select(GuacamoleEventReceipt)))),
                )

        committed = receipt_state()
        assert committed[-2] == 1
        third = admin_client.post("/api/v1/guacamole/events/disconnect", json=disconnect_payload)
        assert third.status_code == 200 and third.json()["replayed"] is True
        assert (
            third.json()["accepted_release_generation"]
            == replay.json()["accepted_release_generation"]
        )
        assert receipt_state() == committed
    with guacamole_db() as session:
        remote_session = session.scalar(select(RemoteSession))
        assert remote_session is not None and remote_session.disconnect_reason == "network"
        loaded_lease = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert (
            loaded_lease is not None and loaded_lease.status == WorkspaceLeaseStatus.FORCE_RELEASED
        )
        actions = session.scalars(select(AuditLog.action)).all()
        assert "GUACAMOLE_SESSION_DISCONNECTED" in actions
