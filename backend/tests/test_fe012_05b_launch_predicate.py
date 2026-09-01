from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    UserStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
)
from app.guacamole.service import resolve_transfer_launch_context


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as value:
        yield value
    Base.metadata.drop_all(engine)
    engine.dispose()


def _context(
    session: Session,
    *,
    intent_status: GuacamoleLaunchIntentStatus,
    intent_expiry: datetime,
    lease_status: WorkspaceLeaseStatus = WorkspaceLeaseStatus.LEASED,
    active_session: bool = False,
) -> tuple[WorkspaceLease, GuacamoleLaunchIntent, str | None]:
    user = User(id=uuid.uuid4(), name="operator", role=UserRole.OPERATOR, status=UserStatus.ACTIVE)
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id=f"hospital-external-{uuid.uuid4()}",
        feishu_record_id=f"record-{uuid.uuid4()}",
        name=f"hospital-{uuid.uuid4()}",
    )
    environment = RemoteEnvironment(
        id=uuid.uuid4(),
        hospital_id=hospital.id,
        name=f"environment-{uuid.uuid4()}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    lease = WorkspaceLease(
        id=uuid.uuid4(),
        workspace_instance_id=uuid.uuid4(),
        remote_environment_id=environment.id,
        user_id=user.id,
        status=lease_status,
        expected_end_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
    )
    reference = f"remote-launch:{uuid.uuid4()}"
    intent = GuacamoleLaunchIntent(
        id=uuid.uuid4(),
        lease_id=lease.id,
        idempotency_key_hash="a" * 64,
        request_fingerprint="b" * 64,
        connection_id="workspace-connection",
        launch_reference=reference,
        status=intent_status,
        expires_at=intent_expiry.replace(tzinfo=None),
    )
    session.add_all([user, hospital, environment, lease, intent])
    active_session_id = None
    if active_session:
        active_session_id = str(uuid.uuid4())
        session.add(
            RemoteSession(
                id=uuid.uuid4(),
                lease_id=lease.id,
                guacamole_session_id=active_session_id,
                connected_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
    session.commit()
    return lease, intent, active_session_id


def test_pending_launch_is_allowed_only_inside_bootstrap_window(session: Session) -> None:
    now = datetime.now(timezone.utc)
    lease, intent, _session_id = _context(
        session,
        intent_status=GuacamoleLaunchIntentStatus.PENDING,
        intent_expiry=now + timedelta(minutes=2),
    )

    resolved = resolve_transfer_launch_context(
        session, lease_id=lease.id, launch_reference=intent.launch_reference, now=now
    )

    assert resolved.intent.status == GuacamoleLaunchIntentStatus.PENDING


def test_expired_pending_launch_is_rejected(session: Session) -> None:
    now = datetime.now(timezone.utc)
    lease, intent, _session_id = _context(
        session,
        intent_status=GuacamoleLaunchIntentStatus.PENDING,
        intent_expiry=now - timedelta(seconds=1),
    )

    with pytest.raises(AppError) as caught:
        resolve_transfer_launch_context(
            session, lease_id=lease.id, launch_reference=intent.launch_reference, now=now
        )

    assert caught.value.code == "GUACAMOLE_LAUNCH_NOT_ACTIVE"


def test_connected_launch_ignores_original_handoff_expiry_with_active_session(
    session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    lease, intent, session_id = _context(
        session,
        intent_status=GuacamoleLaunchIntentStatus.CONNECTED,
        intent_expiry=now - timedelta(hours=1),
        active_session=True,
    )

    resolved = resolve_transfer_launch_context(
        session,
        lease_id=lease.id,
        launch_reference=intent.launch_reference,
        guacamole_session_id=session_id,
        now=now,
    )

    assert resolved.lease.id == lease.id


def test_failed_launch_and_inactive_connected_session_fail_closed(session: Session) -> None:
    now = datetime.now(timezone.utc)
    failed_lease, failed_intent, _session_id = _context(
        session,
        intent_status=GuacamoleLaunchIntentStatus.FAILED,
        intent_expiry=now + timedelta(minutes=2),
    )
    with pytest.raises(AppError) as failed:
        resolve_transfer_launch_context(
            session,
            lease_id=failed_lease.id,
            launch_reference=failed_intent.launch_reference,
            now=now,
        )
    assert failed.value.code == "GUACAMOLE_LAUNCH_NOT_ACTIVE"

    connected_lease, connected_intent, session_id = _context(
        session,
        intent_status=GuacamoleLaunchIntentStatus.CONNECTED,
        intent_expiry=now + timedelta(minutes=2),
        active_session=True,
    )
    active = session.scalar(
        RemoteSession.__table__.select().where(
            RemoteSession.lease_id == connected_lease.id,
            RemoteSession.guacamole_session_id == session_id,
        )
    )
    assert active is not None
    session.query(RemoteSession).filter(RemoteSession.lease_id == connected_lease.id).update(
        {RemoteSession.disconnected_at: (now + timedelta(seconds=1)).replace(tzinfo=None)}
    )
    session.commit()

    with pytest.raises(AppError) as inactive:
        resolve_transfer_launch_context(
            session,
            lease_id=connected_lease.id,
            launch_reference=connected_intent.launch_reference,
            guacamole_session_id=session_id,
            now=now,
        )
    assert inactive.value.code == "GUACAMOLE_BROWSER_SESSION_REVOKED"
