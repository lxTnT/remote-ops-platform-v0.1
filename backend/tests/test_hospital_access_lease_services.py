from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from test_guacamole_adapter import (
    _seed,
    _v1_event_payload,
    _with_browser_session_digest,
)
from test_guacamole_adapter import (
    guacamole_db as guacamole_db,
)

from app.api.errors import AppError
from app.auth.hospital_access import access_group_name_key
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    AuditLog,
    EnvironmentType,
    GuacamoleEventReceipt,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    Hospital,
    HospitalAccessGrant,
    LdapIdentityState,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.guacamole import FakeGuacamoleProvider
from app.guacamole.service import (
    authorize_launch_claim,
    commit_launch_claim,
    launch_lease,
    record_connect_event,
    record_disconnect_event,
)
from app.proxmox.provider import FakeProxmoxProvider
from app.tasks.guacamole_revoke import revoke_unscoped_leases, run_revoke_once
from app.workspaces.service import (
    acquire_lease,
    acquire_lease_with_on_demand_refresh,
    release_lease,
    renew_lease,
    revoke_unauthorized_lease,
)


@pytest.fixture
def scoped_db(guacamole_db, monkeypatch):
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    get_settings.cache_clear()
    try:
        yield guacamole_db
    finally:
        get_settings.cache_clear()


def _grant(factory, *, user_id: UUID, hospital_id: UUID) -> None:
    with factory.begin() as session:
        session.add(HospitalAccessGrant(user_id=user_id, hospital_id=hospital_id))


def _revoke(factory, user_id: UUID) -> None:
    with factory.begin() as session:
        session.execute(delete(HospitalAccessGrant).where(HospitalAccessGrant.user_id == user_id))


def _acquire(service, session, operator, environment, **kwargs):
    return service(
        session,
        environment_id=environment.id,
        user_id=operator.id,
        reason="synthetic lease",
        idempotency_key="synthetic-acquire",
        **kwargs,
    )


def _connect(session, lease_id: UUID, reference: str, connection_id: str, payload):
    return record_connect_event(
        session,
        lease_id=lease_id,
        launch_reference=reference,
        connection_id=connection_id,
        guacamole_session_id=str(payload["guacamole_session_id"]),
        event_id=UUID(str(payload["event_id"])),
        ticket_digest=str(payload["ticket_digest"]),
        browser_session_digest=str(payload["browser_session_digest"]),
        canonicalization_version="v1",
        payload_sha256=str(payload["payload_sha256"]),
    )


def _disconnect(session, lease_id: UUID, reference: str, connection_id: str, connect):
    payload = _v1_event_payload(
        launch={"lease_id": lease_id, "launch_reference": reference},
        connection_id=connection_id,
        session_id=str(connect["guacamole_session_id"]),
        event_type="DISCONNECT",
        disconnect_reason="client",
    )
    digest = str(connect["browser_session_digest"])
    payload = _with_browser_session_digest(payload, digest)
    return record_disconnect_event(
        session,
        lease_id=lease_id,
        launch_reference=reference,
        connection_id=connection_id,
        guacamole_session_id=str(payload["guacamole_session_id"]),
        event_id=UUID(str(payload["event_id"])),
        ticket_digest=str(payload["ticket_digest"]),
        browser_session_digest=digest,
        canonicalization_version="v1",
        payload_sha256=str(payload["payload_sha256"]),
        disconnect_reason="client",
    )


def test_scope_denial_precedes_refresh_or_idempotency_reservation(scoped_db):
    operator, _other, _admin, environment, instance = _seed(scoped_db)
    with scoped_db.begin() as session:
        row = session.get(WorkspaceInstance, instance.id)
        row.proxmox_last_synced_at = None

    provider = FakeProxmoxProvider()
    with scoped_db() as session, pytest.raises(AppError, match="Hospital or environment"):
        _acquire(
            acquire_lease_with_on_demand_refresh, session, operator, environment, provider=provider
        )
    assert provider.calls == []
    with scoped_db() as session:
        assert session.scalar(select(WorkspaceLease)) is None
        assert session.scalar(select(WorkspaceLeaseAcquisition)) is None


def test_lease_replays_require_a_current_grant_but_owner_can_release(scoped_db):
    operator, _other, _admin, environment, _instance = _seed(scoped_db)
    _grant(scoped_db, user_id=operator.id, hospital_id=environment.hospital_id)
    with scoped_db.begin() as session:
        group = AccessGroup(name="support", name_key=access_group_name_key("support"))
        session.add(group)
        session.flush()
        session.add(AccessGroupMember(group_id=group.id, user_id=operator.id))
        session.add(HospitalAccessGrant(group_id=group.id, hospital_id=environment.hospital_id))
        group_id = group.id
    with scoped_db() as session:
        lease_id = _acquire(acquire_lease, session, operator, environment).id
        renew_lease(
            session,
            lease_id=lease_id,
            user_id=operator.id,
            duration_minutes=10,
            idempotency_key="synthetic-renew",
        )

    _revoke(scoped_db, operator.id)
    with scoped_db() as session:
        assert not revoke_unauthorized_lease(session, lease_id)
        assert _acquire(acquire_lease, session, operator, environment).id == lease_id
    with scoped_db.begin() as session:
        session.get(AccessGroup, group_id).enabled = False

    with scoped_db() as session, pytest.raises(AppError) as denied:
        _acquire(acquire_lease, session, operator, environment)
    assert denied.value.code == "HOSPITAL_ACCESS_DENIED"
    with scoped_db() as session, pytest.raises(AppError) as denied:
        renew_lease(
            session,
            lease_id=lease_id,
            user_id=operator.id,
            duration_minutes=10,
            idempotency_key="synthetic-renew",
        )
    assert denied.value.code == "HOSPITAL_ACCESS_DENIED"
    with scoped_db() as session:
        lease = release_lease(session, lease_id=lease_id, user_id=operator.id)
        assert lease.release_reason == "user_release"
        assert lease.status in {WorkspaceLeaseStatus.RELEASING, WorkspaceLeaseStatus.RELEASED}


def test_revocation_during_provider_call_queues_compensation(scoped_db):
    operator, _other, _admin, environment, _instance = _seed(scoped_db)
    _grant(scoped_db, user_id=operator.id, hospital_id=environment.hospital_id)

    class RevokingProvider(FakeGuacamoleProvider):
        def launch(self, **kwargs):
            result = super().launch(**kwargs)
            _revoke(scoped_db, operator.id)
            return result

    provider = RevokingProvider()
    with scoped_db() as session:
        lease_id = _acquire(acquire_lease, session, operator, environment).id
        with pytest.raises(AppError) as denied:
            launch_lease(
                session,
                lease_id=lease_id,
                user_id=operator.id,
                idempotency_key="synthetic-launch",
                provider=provider,
            )
        assert denied.value.code == "HOSPITAL_ACCESS_DENIED"

    with scoped_db() as session:
        intent = session.scalar(select(GuacamoleLaunchIntent))
        assert intent is not None and intent.status == GuacamoleLaunchIntentStatus.EXPIRED
        revoke = session.scalar(select(GuacamoleRevokeOutbox))
        assert revoke is not None
        assert (revoke.launch_reference, revoke.reason, revoke.status) == (
            intent.launch_reference,
            "FORCE_RELEASED",
            "READY",
        )
        assert session.scalar(select(RemoteSession)) is None
    assert len(provider.calls) == 1


@pytest.mark.parametrize("lost_source", ["paused_group", "expired_grant"])
def test_revoke_scan_only_fences_lease_without_remaining_grant(scoped_db, lost_source):
    operator, other, _admin, environment, instance = _seed(scoped_db)
    with scoped_db.begin() as session:
        other_environment = RemoteEnvironment(
            hospital_id=environment.hospital_id,
            name="Synthetic alternate",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        group = AccessGroup(name="support", name_key=access_group_name_key("support"))
        session.add_all([other_environment, group])
        session.flush()
        session.add_all(
            [
                WorkspaceInstance(
                    dedicated_environment_id=other_environment.id,
                    proxmox_node=instance.proxmox_node,
                    proxmox_vm_id=instance.proxmox_vm_id + 1,
                    vm_name="synthetic-alternate",
                    guacamole_connection_id="synthetic-alternate",
                    status=WorkspaceInstanceStatus.AVAILABLE,
                    proxmox_status=ProxmoxStatus.RUNNING,
                    proxmox_last_synced_at=utcnow(),
                ),
                AccessGroupMember(group_id=group.id, user_id=operator.id),
                AccessGroupMember(group_id=group.id, user_id=other.id),
                HospitalAccessGrant(group_id=group.id, hospital_id=environment.hospital_id),
                HospitalAccessGrant(user_id=other.id, hospital_id=environment.hospital_id),
            ]
        )
        group_id = group.id

    with scoped_db() as session:
        lease_id = _acquire(acquire_lease, session, operator, environment).id
        other_lease_id = _acquire(acquire_lease, session, other, other_environment).id
        for owner, target_id in [(operator, lease_id), (other, other_lease_id)]:
            launch_lease(
                session,
                lease_id=target_id,
                user_id=owner.id,
                idempotency_key="synthetic-launch",
                provider=FakeGuacamoleProvider(),
            )

    with scoped_db.begin() as session:
        if lost_source == "paused_group":
            session.get(AccessGroup, group_id).enabled = False
        else:
            grant = session.scalar(
                select(HospitalAccessGrant).where(HospitalAccessGrant.group_id == group_id)
            )
            grant.expires_at = utcnow()

    with scoped_db() as session:
        assert revoke_unscoped_leases(session, settings=get_settings(), now=utcnow()) == 1
        assert session.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.RELEASING
        assert session.get(WorkspaceLease, other_lease_id).status == WorkspaceLeaseStatus.LEASED
        assert session.scalars(select(GuacamoleRevokeOutbox.lease_id)).all() == [lease_id]
        assert revoke_unscoped_leases(session, settings=get_settings(), now=utcnow()) == 0
        assert not session.in_transaction()


@pytest.mark.parametrize("loss", ["grant", "disabled_hospital", "unsynced_hospital", "environment"])
def test_claim_and_launch_replays_deny_revoked_access(scoped_db, loss):
    operator, _other, _admin, environment, _instance = _seed(scoped_db)
    _grant(scoped_db, user_id=operator.id, hospital_id=environment.hospital_id)
    if loss != "grant":
        with scoped_db.begin() as session:
            session.add(
                LdapIdentityState(
                    user_id=operator.id,
                    directory_id=str(uuid4()),
                    object_guid=uuid4(),
                    admission_group_guid=uuid4(),
                    login_name="operator@synthetic.invalid",
                )
            )
    provider = FakeGuacamoleProvider()
    attempt_id = uuid4()
    with scoped_db() as session:
        lease_id = _acquire(acquire_lease, session, operator, environment).id
        launch_args = {
            "lease_id": lease_id,
            "user_id": operator.id,
            "idempotency_key": "synthetic-launch",
            "provider": provider,
        }
        intent = launch_lease(session, **launch_args).intent
        reference = intent.launch_reference
        authorize_args = {
            "lease_id": lease_id,
            "launch_reference": reference,
            "redeem_attempt_id": attempt_id,
            "operation": "INITIAL_REDEEM",
        }
        claim = authorize_launch_claim(session, **authorize_args).claim
        commit_args = {
            "authorization_id": claim.id,
            "lease_id": lease_id,
            "launch_reference": reference,
            "browser_session_digest": "b" * 64,
        }

    if loss == "grant":
        _revoke(scoped_db, operator.id)
    else:
        with scoped_db.begin() as session:
            if loss == "disabled_hospital":
                session.get(Hospital, environment.hospital_id).enabled = False
            elif loss == "unsynced_hospital":
                session.get(Hospital, environment.hospital_id).feishu_record_id = None
            else:
                remote = session.get(RemoteEnvironment, environment.id)
                remote.status = RemoteEnvironmentStatus.MAINTENANCE

    for action, arguments in (
        (launch_lease, launch_args),
        (authorize_launch_claim, authorize_args),
        (commit_launch_claim, commit_args),
    ):
        with scoped_db() as session, pytest.raises(AppError) as denied:
            action(session, **arguments)
        assert denied.value.code == "HOSPITAL_ACCESS_DENIED"
    with scoped_db() as session:
        claim = session.scalar(select(GuacamoleLaunchClaim))
        assert claim is not None and claim.state == "AUTHORIZED"
        assert session.scalar(select(RemoteSession)) is None
        assert revoke_unscoped_leases(session, settings=get_settings(), now=utcnow()) == 1
        assert session.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.RELEASING
        assert session.scalars(select(GuacamoleRevokeOutbox.lease_id)).all() == [lease_id]
    assert len(provider.calls) == 1


@pytest.mark.parametrize(
    ("connect_before_revoke", "expired", "reconnect"),
    [
        (True, None, False),
        (False, None, False),
        (False, "handoff", False),
        (False, "lease", False),
        (False, "handoff", True),
    ],
)
def test_connect_revocation_preserves_release_witness_only(
    scoped_db, connect_before_revoke, expired, reconnect
):
    operator, _other, _admin, environment, instance = _seed(scoped_db)
    _grant(scoped_db, user_id=operator.id, hospital_id=environment.hospital_id)
    with scoped_db() as session:
        lease_id = _acquire(acquire_lease, session, operator, environment).id
        intent = launch_lease(
            session,
            lease_id=lease_id,
            user_id=operator.id,
            idempotency_key="synthetic-launch",
            provider=FakeGuacamoleProvider(),
        ).intent
        reference = intent.launch_reference
        claim = authorize_launch_claim(
            session,
            lease_id=lease_id,
            launch_reference=reference,
            redeem_attempt_id=uuid4(),
            operation="INITIAL_REDEEM",
        ).claim
        commit_launch_claim(
            session,
            authorization_id=claim.id,
            lease_id=lease_id,
            launch_reference=reference,
            browser_session_digest="b" * 64,
        )
        payload = _v1_event_payload(
            launch={"lease_id": lease_id, "launch_reference": reference},
            connection_id=instance.guacamole_connection_id,
            session_id="scope-checked-synthetic-session",
            event_type="CONNECT",
        )
        if connect_before_revoke or reconnect:
            result = _connect(
                session, lease_id, reference, instance.guacamole_connection_id, payload
            )
            assert result.lease.status == WorkspaceLeaseStatus.IN_USE
        if reconnect:
            result = _disconnect(
                session, lease_id, reference, instance.guacamole_connection_id, payload
            )
            assert result.lease.status == WorkspaceLeaseStatus.DISCONNECTED
            claim = authorize_launch_claim(
                session,
                lease_id=lease_id,
                launch_reference=reference,
                redeem_attempt_id=uuid4(),
                operation="RECONNECT",
            ).claim
            commit_launch_claim(
                session,
                authorization_id=claim.id,
                lease_id=lease_id,
                launch_reference=reference,
                browser_session_digest="d" * 64,
            )
            payload = _with_browser_session_digest(
                _v1_event_payload(
                    launch={"lease_id": lease_id, "launch_reference": reference},
                    connection_id=instance.guacamole_connection_id,
                    session_id="scope-checked-synthetic-reconnect",
                    event_type="CONNECT",
                ),
                "d" * 64,
            )

    old_clock_error = "HOSPITAL_ACCESS_DENIED"
    if expired is not None:
        old_time = utcnow() - timedelta(seconds=1)
        with scoped_db.begin() as session:
            if expired == "lease":
                lease = session.get(WorkspaceLease, lease_id)
                lease.started_at = old_time - timedelta(minutes=1)
                lease.expected_end_at = old_time
                old_clock_error = "LEASE_EXPIRED"
            else:
                session.get(GuacamoleLaunchIntent, intent.id).expires_at = old_time
                session.get(GuacamoleLaunchClaim, claim.id).claim_expires_at = old_time
                old_clock_error = "GUACAMOLE_LAUNCH_EXPIRED"
        with scoped_db() as session, pytest.raises(AppError) as clock_error:
            _connect(session, lease_id, reference, instance.guacamole_connection_id, payload)
        assert clock_error.value.code == old_clock_error

    _revoke(scoped_db, operator.id)
    if not connect_before_revoke:
        for _ in range(2):
            with scoped_db() as session, pytest.raises(AppError) as denied:
                _connect(session, lease_id, reference, instance.guacamole_connection_id, payload)
            assert denied.value.code == "HOSPITAL_ACCESS_RELEASE_PENDING"
            assert denied.value.status_code == 503
        with scoped_db() as session:
            assert session.scalar(
                select(RemoteSession).where(
                    RemoteSession.guacamole_session_id == payload["guacamole_session_id"]
                )
            ) is None
            assert session.get(GuacamoleEventReceipt, UUID(str(payload["event_id"]))) is None
            failures = session.scalars(
                select(AuditLog.change_summary).where(
                    AuditLog.action == "GUACAMOLE_CONNECT_EVENT_REJECTED"
                )
            ).all()
            assert failures == ([{"error_code": old_clock_error}] if expired is not None else [])
        with scoped_db() as session, pytest.raises(AppError) as rejected:
            _connect(
                session,
                lease_id,
                reference,
                instance.guacamole_connection_id,
                _with_browser_session_digest(payload, "c" * 64),
            )
        assert rejected.value.code == "REMOTE_EVENT_UNAUTHORIZED"
        with scoped_db() as session, pytest.raises(AppError) as legacy_denied:
            record_connect_event(
                session,
                lease_id=lease_id,
                launch_reference=reference,
                connection_id=instance.guacamole_connection_id,
                guacamole_session_id=str(payload["guacamole_session_id"]),
            )
        assert legacy_denied.value.code == old_clock_error
        assert legacy_denied.value.status_code == (409 if expired is not None else 404)

    with scoped_db() as session:
        assert revoke_unauthorized_lease(session, lease_id)
        assert not revoke_unauthorized_lease(session, lease_id)
        revoke = session.scalar(select(GuacamoleRevokeOutbox))
        assert revoke is not None and revoke.required_for_release
        release = session.scalar(
            select(AuditLog).where(AuditLog.action == "LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED")
        )
        assert release is not None and release.object_id == lease_id
        reference_generation = revoke.release_generation
        session.rollback()
        result = _connect(session, lease_id, reference, instance.guacamole_connection_id, payload)
        assert result.replayed == connect_before_revoke
        assert result.lease.status == WorkspaceLeaseStatus.RELEASING
        assert result.current_release_generation == reference_generation
        assert result.remote_session.release_generation == reference_generation

    with scoped_db() as session:
        delivered = run_revoke_once(session, FakeGuacamoleProvider(), settings=get_settings())
        assert delivered is not None and delivered.status == "SUCCEEDED"
        session.rollback()
        closed = _disconnect(
            session, lease_id, reference, instance.guacamole_connection_id, payload
        )
        assert closed.remote_session.disconnected_at is not None
        assert closed.accepted_release_generation == reference_generation
        assert closed.current_release_generation == reference_generation
        assert closed.lease.status == WorkspaceLeaseStatus.FORCE_RELEASED
