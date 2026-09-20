"""Deterministic local scheduler contracts; these do not certify MySQL locks."""

import json
import multiprocessing
import time
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import func, select
from test_proxmox_adapter import _seed, _snapshot
from test_proxmox_adapter import proxmox_db as _proxmox_db

from app.core.config import ProxmoxRefreshSettings
from app.db.models import (
    AuditLog,
    FileTransferRecord,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    ProxmoxRefreshControl,
    RemoteEnvironment,
    RemoteSession,
    TransferDirection,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
)
from app.proxmox.provider import ProxmoxFailureReason, ProxmoxProviderError
from app.proxmox.service import (
    complete_locked_observation,
    invalidate_observation_binding,
    reserve_locked_observation,
)
from app.tasks.proxmox_refresh_scheduler import (
    ClockGuard,
    CoverageAlarm,
    IsolatedProxmoxProvider,
    coverage_metrics,
    eligibility_reason,
    failure_delay,
    health_status,
    initial_due,
    run_refresh_tick,
    success_due,
)
from app.tasks.proxmox_refresh_scheduler import (
    settle_pending as _settle_pending,
)

proxmox_db = _proxmox_db


def settle_pending(*args, **kwargs):
    kwargs.setdefault("current_provider_identity", "unit-provider")
    return _settle_pending(*args, **kwargs)


def test_success_refresh_target_is_independent_of_hard_ttl():
    now = datetime(2026, 9, 12)
    for number in range(100):
        instance_id = UUID(int=number)
        due = success_due(instance_id, now)
        assert now + timedelta(seconds=270) <= due <= now + timedelta(seconds=300)
        assert due == success_due(instance_id, now)
        assert due == success_due(instance_id, now, ttl=1800)
        assert now <= initial_due(instance_id, now) <= now + timedelta(seconds=30)


@pytest.mark.parametrize("reason", ["timeout", "abandoned", "provider_unavailable"])
def test_transport_backoff_is_bounded_and_never_immediate(reason):
    values = [failure_delay(UUID(int=1), n, reason) for n in range(1, 15)]
    assert all(30 <= value <= 300 for value in values)
    assert values[0] <= 36
    assert values[-1] == 300


@pytest.mark.parametrize(
    "reason",
    ["unauthorized", "forbidden", "tls_error", "not_configured", "not_found", "malformed_response"],
)
def test_configuration_and_response_errors_are_rechecked(reason):
    assert failure_delay(UUID(int=1), 1, reason) == 300


@pytest.mark.parametrize(
    "fact",
    [
        "lease",
        "slot",
        "session",
        "intent",
        "authorized",
        "committed",
        "consumed",
        "revoke",
        "transfer",
    ],
)
def test_each_activity_fact_independently_blocks_background(proxmox_db, fact):
    operator, _, instance = _seed(proxmox_db)
    now = datetime(2026, 9, 12)
    with proxmox_db() as session:
        instance = session.merge(instance)
        instance.guacamole_connection_id = "redacted-connection"
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=instance.dedicated_environment_id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=now,
            expected_end_at=now,
            release_generation=1,
        )
        session.add(lease)
        session.flush()
        assert eligibility_reason(session, instance, now) is None
        if fact == "lease":
            lease.status = WorkspaceLeaseStatus.DISCONNECTED
        elif fact == "slot":
            session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        elif fact == "session":
            session.add(RemoteSession(lease_id=lease.id, guacamole_session_id="redacted-session"))
        elif fact == "intent":
            session.add(
                GuacamoleLaunchIntent(
                    lease_id=lease.id,
                    idempotency_key_hash="a" * 64,
                    request_fingerprint="b" * 64,
                    connection_id="redacted-connection",
                    launch_reference="redacted-launch",
                    status=GuacamoleLaunchIntentStatus.PENDING,
                    expires_at=now + timedelta(seconds=30),
                )
            )
        elif fact in {"authorized", "committed", "consumed"}:
            session.add(
                GuacamoleLaunchClaim(
                    lease_id=lease.id,
                    launch_reference="redacted-launch",
                    redeem_attempt_id=UUID(int=2),
                    operation="CONNECT",
                    state=fact.upper(),
                    claim_expires_at=now + timedelta(seconds=30),
                )
            )
        elif fact == "revoke":
            session.add(
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference="redacted-launch",
                    reason="release",
                    status="DEAD_LETTER",
                    required_for_release=True,
                    release_generation=1,
                )
            )
        elif fact == "transfer":
            session.add(
                FileTransferRecord(
                    lease_id=lease.id,
                    operator_id=operator.id,
                    transfer_id="redacted-transfer",
                    direction=TransferDirection.UPLOAD,
                    extension="txt",
                    file_name_digest="a" * 64,
                    reason_code="STARTED",
                )
            )
        session.flush()
        assert eligibility_reason(session, instance, now) is not None


def test_clock_rollback_needs_explicit_clearance_and_three_stable_ticks():
    now = datetime(2026, 9, 12)
    control = SimpleNamespace(time_block=False, heartbeat_at=now)
    guard = ClockGuard()
    assert guard.check(now, 0, control)
    assert not guard.check(now - timedelta(seconds=5), 15, control)
    assert control.time_block
    assert not guard.check(now + timedelta(seconds=10), 30, control)
    control.time_block = False
    assert not guard.check(now + timedelta(seconds=25), 45, control)
    assert not guard.check(now + timedelta(seconds=40), 60, control)
    assert guard.check(now + timedelta(seconds=55), 75, control)


class FakeClock:
    def __init__(self):
        self.db = datetime(2026, 9, 12)
        self.elapsed = 100.0

    def advance(self, seconds):
        self.db += timedelta(seconds=seconds)
        self.elapsed += seconds


def _scheduler_seed(factory):
    _, _, instance = _seed(factory)
    with factory() as session:
        instance = session.merge(instance)
        instance.guacamole_connection_id = "redacted-connection"
        instance.proxmox_refresh_next_attempt_at = datetime(2026, 9, 11)
        control = session.get(ProxmoxRefreshControl, 1)
        if control is None:
            session.add(ProxmoxRefreshControl(id=1, enabled=True))
        else:
            control.enabled = True
        session.commit()
    return instance.id


def _pending(factory, instance_id, clock):
    with factory() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        ticket = reserve_locked_observation(
            instance,
            now=clock.db,
            timeout_seconds=8,
            trigger="BACKGROUND",
            monotonic_start=clock.elapsed,
            provider_identity="unit-provider",
        )
        control = session.get(ProxmoxRefreshControl, 1)
        control.owner_hash = "a" * 64
        control.claim_until = clock.db + timedelta(seconds=30)
        instance.proxmox_refresh_claim_until = control.claim_until
        control.pending_instance_id = instance.id
        control.pending_generation = ticket.generation
        control.pending_binding_revision = ticket.binding_revision
        control.pending_binding_hash = ticket.binding_hash
        control.pending_owner_hash = ticket.claim_hash
        control.pending_deadline = ticket.deadline_at
        session.commit()
        return ticket


@pytest.mark.parametrize("recovery", [False, True])
def test_timeout_settlement_is_once_and_sets_future_due(proxmox_db, recovery):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()
    _pending(proxmox_db, instance_id, clock)
    clock.advance(31 if recovery else 8)
    with proxmox_db() as session:
        assert (
            settle_pending(
                session,
                expected_owner="a" * 64,
                now=clock.db,
                recovery=recovery,
                exit_confirmed=True,
            )
            == "SETTLED"
        )
        session.commit()
        assert (
            settle_pending(
                session,
                expected_owner="a" * 64,
                now=clock.db,
                recovery=recovery,
                exit_confirmed=True,
            )
            == "NO_PENDING"
        )
        instance = session.get(WorkspaceInstance, instance_id)
        assert instance.proxmox_refresh_failure_count == 1
        assert instance.observation_result == "FAILURE"
        assert instance.observation_deadline_at is None
        assert instance.proxmox_last_synced_at is None
        assert instance.proxmox_refresh_next_attempt_at > clock.db
        assert session.scalar(select(func.count()).select_from(AuditLog)) == 1


@pytest.mark.parametrize("newer", ["foreground", "aba", "new_owner", "provider"])
def test_old_recovery_cannot_overwrite_new_facts(proxmox_db, newer):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()
    _pending(proxmox_db, instance_id, clock)
    clock.advance(31)
    with proxmox_db() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        if newer == "new_owner":
            instance.proxmox_refresh_claim_hash = "b" * 64
        elif newer != "provider":
            instance.observation_generation += 1
            if newer == "aba":
                instance.observation_binding_revision += 2
            else:
                instance.proxmox_last_synced_at = clock.db
                instance.observation_result = "SUCCESS"
        session.commit()
        assert (
            settle_pending(
                session,
                expected_owner="a" * 64,
                now=clock.db,
                recovery=True,
                exit_confirmed=True,
                current_provider_identity="changed-provider"
                if newer == "provider"
                else "unit-provider",
            )
            == "SUPERSEDED"
        )
        session.commit()
        assert instance.proxmox_refresh_failure_count == 0
        assert instance.proxmox_last_error_at is None
        if newer == "new_owner":
            assert instance.proxmox_refresh_claim_hash == "b" * 64


def test_recovery_requires_process_exit_and_trusted_clock(proxmox_db):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()
    _pending(proxmox_db, instance_id, clock)
    clock.advance(31)
    with proxmox_db() as session:
        assert (
            settle_pending(session, expected_owner="a" * 64, now=clock.db, recovery=True)
            == "EXIT_UNCONFIRMED"
        )
        session.get(ProxmoxRefreshControl, 1).time_block = True
        session.commit()
        assert (
            settle_pending(
                session, expected_owner="a" * 64, now=clock.db, recovery=True, exit_confirmed=True
            )
            == "TIME_BLOCKED"
        )
        assert session.get(WorkspaceInstance, instance_id).proxmox_refresh_failure_count == 0


@pytest.mark.parametrize("duration,failed", [(0.1, False), (8, True), (9, True)])
def test_tick_network_is_outside_transaction_and_deadlines_are_strict(proxmox_db, duration, failed):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()
    config = ProxmoxRefreshSettings(
        database_url="sqlite://", proxmox_background_refresh_enabled=True
    )
    with proxmox_db() as session:

        class Provider:
            def get_vm_status(self, **kwargs):
                assert not session.in_transaction()
                assert kwargs["timeout_seconds"] <= 8
                clock.advance(duration)
                return replace(_snapshot(), collected_at=clock.db)

        result = run_refresh_tick(
            session,
            Provider(),
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=clock.advance,
        )
        instance = session.get(WorkspaceInstance, instance_id)
        assert result.attempted == 1
        assert result.failed == int(failed)
        assert result.succeeded == int(not failed)
        assert instance.observation_result == ("FAILURE" if failed else "SUCCESS")
        assert session.get(ProxmoxRefreshControl, 1).pending_instance_id is None
        assert instance.proxmox_refresh_next_attempt_at > clock.db


def test_crash_pending_is_settled_before_another_call(proxmox_db):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()
    config = ProxmoxRefreshSettings(
        database_url="sqlite://", proxmox_background_refresh_enabled=True
    )

    class CrashProvider:
        calls = 0

        def get_vm_status(self, **kwargs):
            self.calls += 1
            raise SystemExit("injected process exit")

    provider = CrashProvider()
    with proxmox_db() as session, pytest.raises(SystemExit):
        run_refresh_tick(
            session,
            provider,
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=clock.advance,
        )
    clock.advance(31)
    with proxmox_db() as session:
        result = run_refresh_tick(
            session,
            provider,
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=clock.advance,
            exit_confirmed=True,
        )
        assert result.reclaimed == 1
        assert result.attempted == 0
        assert provider.calls == 1
        assert session.get(WorkspaceInstance, instance_id).proxmox_refresh_failure_count == 1


@pytest.mark.parametrize("wall_delta,mono_delta", [(-1, 1), (4, 0.1), (1, 4)])
def test_shared_completion_rejects_clock_anomaly(proxmox_db, wall_delta, mono_delta):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()

    with proxmox_db() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        seed_started_at = clock.db - timedelta(seconds=10)
        seed_ticket = reserve_locked_observation(
            instance,
            now=seed_started_at,
            timeout_seconds=8,
            trigger="ADMIN",
            monotonic_start=clock.elapsed - 10,
            provider_identity="unit-provider",
        )
        seeded = complete_locked_observation(
            session,
            instance,
            seed_ticket,
            snapshot=replace(_snapshot(), collected_at=seed_started_at),
            received_at=seed_started_at + timedelta(seconds=1),
            monotonic_now=clock.elapsed - 9,
            current_provider_identity="unit-provider",
        )
        assert seeded.accepted
        instance.proxmox_refresh_next_attempt_at = clock.db
        sample_facts = (
            instance.proxmox_status,
            instance.proxmox_status_reason,
            instance.proxmox_observed_name,
            instance.proxmox_last_synced_at,
            instance.observation_received_at,
            instance.observation_result,
            instance.observation_settled_generation,
            instance.proxmox_refresh_failure_count,
            instance.proxmox_last_error_at,
            instance.proxmox_refresh_next_attempt_at,
        )
        session.commit()

    ticket = _pending(proxmox_db, instance_id, clock)
    with proxmox_db() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        assert instance.observation_generation == ticket.generation
        assert instance.proxmox_refresh_claim_hash == ticket.claim_hash
        assert instance.observation_deadline_at == ticket.deadline_at
        result = complete_locked_observation(
            session,
            instance,
            ticket,
            snapshot=replace(_snapshot(), collected_at=clock.db),
            received_at=clock.db + timedelta(seconds=wall_delta),
            monotonic_now=clock.elapsed + mono_delta,
            current_provider_identity="unit-provider",
        )
        assert not result.accepted
        assert result.reason == "TIME_ANOMALY"
        assert (
            instance.proxmox_status,
            instance.proxmox_status_reason,
            instance.proxmox_observed_name,
            instance.proxmox_last_synced_at,
            instance.observation_received_at,
            instance.observation_result,
            instance.observation_settled_generation,
            instance.proxmox_refresh_failure_count,
            instance.proxmox_last_error_at,
            instance.proxmox_refresh_next_attempt_at,
        ) == sample_facts
        assert instance.observation_generation == ticket.generation
        assert instance.proxmox_refresh_claim_hash == ticket.claim_hash
        assert instance.observation_deadline_at == ticket.deadline_at
        assert instance.proxmox_refresh_failure_count == 0

        discarded = list(
            session.scalars(
                select(AuditLog).where(
                    AuditLog.object_type == "WORKSPACE_INSTANCE",
                    AuditLog.object_id == instance_id,
                    AuditLog.result == "DISCARDED",
                )
            ).all()
        )
        assert len(discarded) == 1
        assert discarded[0].change_summary is not None
        assert discarded[0].change_summary["reason"] == "TIME_ANOMALY"
        assert discarded[0].change_summary["result"] == "DISCARDED"

        successful = list(
            session.scalars(
                select(AuditLog).where(
                    AuditLog.object_type == "WORKSPACE_INSTANCE",
                    AuditLog.object_id == instance_id,
                    AuditLog.result == "SUCCESS",
                )
            ).all()
        )
        assert len(successful) == 1


def test_binding_change_invalidates_old_failure_but_keeps_history(proxmox_db):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()
    ticket = _pending(proxmox_db, instance_id, clock)
    with proxmox_db() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        complete_locked_observation(
            session,
            instance,
            ticket,
            failure_reason="provider_unavailable",
            received_at=clock.db + timedelta(seconds=1),
            monotonic_now=clock.elapsed + 1,
            current_provider_identity="unit-provider",
        )
        assert instance.observation_result == "FAILURE"
        old_error_at = instance.proxmox_last_error_at
        invalidate_observation_binding(instance)
        assert instance.observation_result is None
        assert instance.proxmox_status_reason == "binding_changed"
        assert instance.proxmox_last_error_at == old_error_at
        assert instance.observation_generation > instance.observation_applied_generation


def test_provider_future_clock_blocks_background_and_preserves_pending(proxmox_db):
    instance_id = _scheduler_seed(proxmox_db)
    clock = FakeClock()

    class FutureProvider:
        def get_vm_status(self, **kwargs):
            return replace(_snapshot(), collected_at=clock.db + timedelta(seconds=3))

    config = ProxmoxRefreshSettings(
        database_url="sqlite://", proxmox_background_refresh_enabled=True
    )
    with proxmox_db() as session:
        result = run_refresh_tick(
            session,
            FutureProvider(),
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=clock.advance,
        )
        assert result.mode == "TIME_BLOCKED"
        assert session.get(ProxmoxRefreshControl, 1).time_block
        assert session.get(ProxmoxRefreshControl, 1).pending_instance_id == instance_id
        assert session.get(WorkspaceInstance, instance_id).proxmox_last_synced_at is None


def test_short_scan_interval_cannot_increase_shared_dispatch_rate(proxmox_db):
    _scheduler_seed(proxmox_db)
    clock = FakeClock()
    config = ProxmoxRefreshSettings(
        database_url="sqlite://",
        proxmox_background_refresh_enabled=True,
        proxmox_background_refresh_interval_seconds=6,
        proxmox_background_refresh_round_budget_seconds=4,
        proxmox_background_refresh_request_timeout_seconds=2,
    )

    class Provider:
        calls = 0

        def get_vm_status(self, **kwargs):
            self.calls += 1
            return replace(_snapshot(), collected_at=clock.db)

    provider = Provider()
    with proxmox_db() as session:
        first = run_refresh_tick(
            session,
            provider,
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=clock.advance,
        )
        assert first.attempted == 1
    clock.advance(6)
    with proxmox_db() as session:
        second = run_refresh_tick(
            session,
            provider,
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=clock.advance,
        )
        assert second.mode == "INTERVAL_WAIT"
        assert provider.calls == 1


def test_persistent_cursor_serves_fifty_due_members_with_one_call_per_round(proxmox_db):
    instance_id = _scheduler_seed(proxmox_db)
    with proxmox_db() as session:
        first = session.get(WorkspaceInstance, instance_id)
        environment = session.get(RemoteEnvironment, first.dedicated_environment_id)
        pool = WorkspacePool(name="redacted-pool", enabled=True, compatibility_key="compatible")
        session.add(pool)
        session.flush()
        environment.workspace_policy = WorkspacePolicy.POOL
        environment.workspace_pool_id = pool.id
        first.dedicated_environment_id = None
        first.pool_id = pool.id
        first.compatibility_key = pool.compatibility_key
        for index in range(1, 50):
            session.add(
                WorkspaceInstance(
                    pool_id=pool.id,
                    proxmox_node="redacted-node",
                    proxmox_vm_id=100 + index,
                    vm_name="redacted-vm",
                    guacamole_connection_id=f"redacted-{index}",
                    compatibility_key=pool.compatibility_key,
                    status=WorkspaceInstanceStatus.AVAILABLE,
                    proxmox_refresh_next_attempt_at=datetime(2026, 9, 11),
                )
            )
        session.commit()
    clock = FakeClock()
    config = ProxmoxRefreshSettings(
        database_url="sqlite://",
        proxmox_background_refresh_enabled=True,
        proxmox_background_refresh_batch_size=1,
    )
    calls = set()

    class Provider:
        def get_vm_status(self, **kwargs):
            calls.add(kwargs["vm_id"])
            clock.advance(0.01)
            return replace(_snapshot(), vm_id=kwargs["vm_id"], collected_at=clock.db)

    for _ in range(50):
        # A new Session, owner and clock guard models scheduler restarts; the
        # cursor and due state must remain in MySQL (SQLite here is unit only).
        with proxmox_db() as session:
            result = run_refresh_tick(
                session,
                Provider(),
                settings=config,
                clock=lambda _: clock.db,
                monotonic=lambda: clock.elapsed,
                sleep=clock.advance,
            )
            assert result.attempted == 1
            assert result.scanned <= 100
        clock.advance(15)
    assert len(calls) == 50


class BlockingProvider:
    def __init__(self, settings):
        pass

    def get_vm_status(self, **kwargs):
        time.sleep(10)
        return _snapshot()


def test_isolated_provider_kills_and_joins_a_hung_child():
    before = {child.pid for child in multiprocessing.active_children()}
    provider = IsolatedProxmoxProvider(None, provider_factory=BlockingProvider)
    started = time.monotonic()
    with pytest.raises(ProxmoxProviderError) as error:
        provider.get_vm_status("redacted-node", 100, timeout_seconds=0.3)
    assert error.value.reason == ProxmoxFailureReason.TIMEOUT
    assert time.monotonic() - started < 3
    assert {child.pid for child in multiprocessing.active_children()} == before


def test_duplicate_dispatch_stops_background_without_a_second_provider_call(proxmox_db):
    instance_id = _scheduler_seed(proxmox_db)
    config = ProxmoxRefreshSettings(
        database_url="sqlite://", proxmox_background_refresh_enabled=True
    )
    provider = IsolatedProxmoxProvider(config)
    provider._dispatch_lock.acquire()
    clock = FakeClock()
    try:
        with proxmox_db() as session:
            result = run_refresh_tick(
                session,
                provider,
                settings=config,
                clock=lambda _: clock.db,
                monotonic=lambda: clock.elapsed,
                sleep=clock.advance,
            )
            assert result.mode == "DUPLICATE_CALL_BLOCKED"
            assert result.duplicate_call == 1
            assert not session.get(ProxmoxRefreshControl, 1).enabled
            assert session.get(WorkspaceInstance, instance_id).observation_result is None
            assert provider.stopping()
    finally:
        provider._dispatch_lock.release()


def test_hard_exit_guarantee_is_restricted_to_production_child(monkeypatch):
    config = ProxmoxRefreshSettings(database_url="sqlite://")
    provider = IsolatedProxmoxProvider(config)
    monkeypatch.setattr("app.tasks.proxmox_refresh_scheduler.sys.platform", "win32")
    assert not provider.hard_exit_guaranteed()
    monkeypatch.setattr("app.tasks.proxmox_refresh_scheduler.sys.platform", "linux")
    assert provider.hard_exit_guaranteed()
    injected = IsolatedProxmoxProvider(config, provider_factory=lambda _: None)
    assert not injected.hard_exit_guaranteed()


def test_health_distinguishes_liveness_from_pve_degradation(tmp_path):
    path = tmp_path / "health.json"
    for mode in ("DISABLED", "DEGRADED", "ACTIVE"):
        path.write_text(json.dumps({"heartbeat": 100, "mode": mode}))
        assert health_status(path, wall_time=145)
        assert not health_status(path, wall_time=145.1)
        assert not health_status(path, wall_time=99)


def test_coverage_denominators_and_persistent_lag_alerts(proxmox_db):
    instance_id = _scheduler_seed(proxmox_db)
    now = datetime(2026, 9, 12)
    with proxmox_db() as session:
        metrics = coverage_metrics(session, now)
        assert metrics["eligible"] == 1
        assert metrics["success_group"] == 0
        assert metrics["coverage_330"] is None
        alarm = CoverageAlarm()
        assert "DUE_LAG" not in alarm.update(metrics)
        assert "STALE_COVERAGE" in alarm.update(metrics)
        assert "DUE_LAG" in alarm.update(metrics)
        instance = session.get(WorkspaceInstance, instance_id)
        instance.proxmox_last_synced_at = now - timedelta(seconds=300)
        instance.observation_result = "SUCCESS"
        session.commit()
        metrics = coverage_metrics(session, now)
        assert metrics["success_group"] == 1
        assert metrics["coverage_330"] == metrics["coverage_900"] == 1
        instance.observation_result = "FAILURE"
        session.commit()
        metrics = coverage_metrics(session, now)
        assert metrics["failure_group"] == 1
        assert metrics["success_group"] == 0
