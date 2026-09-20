"""Opt-in MySQL 8.4 acceptance assets. No SQLite or automatic DB discovery.

Run only in a separately approved empty database named fe01220_test_<suffix>:
RUN_FE01220_MYSQL=1, FE01220_MYSQL_DISPOSABLE=1, FE01220_MYSQL_URL=<controlled secret>.
The suite owns that disposable schema, migrates it, and removes only its tables.
No live PVE is called. Company/Compose validation remains a separate gate.
"""

from __future__ import annotations

import multiprocessing
import os
import re
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from test_fe012_20_scheduler import FakeClock, _pending, _scheduler_seed
from test_proxmox_adapter import _snapshot

from alembic import command
from app.api.errors import AppError
from app.core.config import ProxmoxRefreshSettings, get_settings
from app.db.base import Base
from app.db.models import ProxmoxRefreshControl, ProxmoxStatus, User, WorkspaceInstance
from app.proxmox.provider import ProxmoxFailureReason, ProxmoxProviderError, ProxmoxVmSnapshot
from app.proxmox.service import (
    complete_locked_observation,
    invalidate_observation_binding,
    provider_identity,
    refresh_workspace_instance,
    reserve_locked_observation,
)
from app.tasks.proxmox_refresh_scheduler import database_now, run_refresh_tick
from app.tasks.proxmox_refresh_scheduler import settle_pending as _settle_pending


def settle_pending(*args, **kwargs):
    kwargs.setdefault("current_provider_identity", "unit-provider")
    return _settle_pending(*args, **kwargs)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FE01220_MYSQL") != "1",
    reason="PENDING: dedicated MySQL 8.4 test window not enabled",
)


@pytest.fixture
def mysql_factory(monkeypatch):
    assert os.getenv("FE01220_MYSQL_DISPOSABLE") == "1", "disposable schema ownership required"
    raw = os.environ["FE01220_MYSQL_URL"]
    url = make_url(raw)
    assert url.get_backend_name() == "mysql"
    assert re.fullmatch(r"fe01220_test_[a-z0-9_]+", url.database or ""), (
        "isolated test schema required"
    )
    engine = create_engine(raw, isolation_level="READ COMMITTED", pool_pre_ping=True)
    with engine.connect() as connection:
        assert str(connection.scalar(text("SELECT VERSION()"))).startswith("8.4.")
        assert not inspect(connection).get_table_names(), "test database must start empty"
    monkeypatch.setenv("APP_DATABASE_URL", raw)
    get_settings.cache_clear()
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == ["20260912_0022"]
    command.upgrade(config, "20260901_0021")
    assert "observation_generation" not in {
        item["name"] for item in inspect(engine).get_columns("workspace_instances")
    }
    command.upgrade(config, "20260912_0022")
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        # The guarded, initially empty schema contains only this test's rows.
        Base.metadata.drop_all(engine)
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
        engine.dispose()
        get_settings.cache_clear()


def _claim_process(raw, barrier, counter, output):
    engine = create_engine(raw, isolation_level="READ COMMITTED")
    config = ProxmoxRefreshSettings(database_url=raw, proxmox_background_refresh_enabled=True)

    class Provider:
        def get_vm_status(self, **kwargs):
            with counter.get_lock():
                counter.value += 1
            time.sleep(0.5)
            with Session(engine) as sample:
                return replace(_snapshot(), collected_at=database_now(sample))

    barrier.wait(10)
    with Session(engine, expire_on_commit=False) as session:
        result = run_refresh_tick(session, Provider(), settings=config)
        output.put((result.attempted, result.mode))
    engine.dispose()


def test_two_processes_share_one_global_background_slot(mysql_factory):
    _scheduler_seed(mysql_factory)
    context = multiprocessing.get_context("spawn")
    barrier, counter, output = context.Barrier(2), context.Value("i", 0), context.Queue()
    raw = os.environ["FE01220_MYSQL_URL"]
    workers = [
        context.Process(target=_claim_process, args=(raw, barrier, counter, output))
        for _ in range(2)
    ]
    try:
        for worker in workers:
            worker.start()
        results = [output.get(timeout=20) for _ in workers]
        for worker in workers:
            worker.join(5)
            assert worker.exitcode == 0
        assert sum(item[0] for item in results) == 1
        assert counter.value == 1
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join(5)


_MYSQL_OBSERVATION_FIELDS = (
    "proxmox_status",
    "proxmox_status_reason",
    "proxmox_observed_name",
    "proxmox_uptime_seconds",
    "proxmox_cpu_usage",
    "proxmox_memory_used_bytes",
    "proxmox_memory_max_bytes",
    "proxmox_last_synced_at",
    "proxmox_last_error_at",
    "proxmox_last_error_code",
    "observation_generation",
    "observation_applied_generation",
    "observation_settled_generation",
    "observation_binding_revision",
    "observation_started_at",
    "observation_received_at",
    "observation_deadline_at",
    "observation_binding_hash",
    "proxmox_refresh_claim_hash",
    "proxmox_refresh_claim_until",
    "proxmox_refresh_next_attempt_at",
    "proxmox_refresh_failure_count",
    "observation_result",
)


def _mysql_observation_state(instance: WorkspaceInstance) -> tuple[object, ...]:
    return tuple(getattr(instance, field) for field in _MYSQL_OBSERVATION_FIELDS)


@pytest.mark.parametrize("newer_result", ["success", "failure"])
@pytest.mark.parametrize("older_result", ["success", "failure"])
def test_mysql_facade_reloads_current_generation_after_newer_writer(
    mysql_factory, newer_result, older_result
):
    """Opt-in MySQL assets cover both completion branches with one provider class."""

    instance_id = _scheduler_seed(mysql_factory)
    with mysql_factory() as setup:
        actor_id = setup.scalar(select(User.id))
        assert actor_id is not None
    newer_state: dict[str, tuple[object, ...]] = {}

    class ScenarioProvider:
        def __init__(self, result: str, status: ProxmoxStatus, before=None) -> None:
            self.result = result
            self.status = status
            self.before = before

        def get_vm_status(self, **kwargs) -> ProxmoxVmSnapshot:
            del kwargs
            if self.before is not None:
                self.before()
            if self.result == "failure":
                raise ProxmoxProviderError(ProxmoxFailureReason.TIMEOUT)
            return replace(_snapshot(), status=self.status)

    def run_newer() -> None:
        with mysql_factory() as newer:
            if newer_result == "failure":
                with pytest.raises(AppError) as error:
                    refresh_workspace_instance(
                        newer,
                        instance_id=instance_id,
                        actor_user_id=actor_id,
                        provider=ScenarioProvider("failure", ProxmoxStatus.STOPPED),
                        timeout_seconds=8,
                    )
                assert error.value.code == "PROXMOX_UNAVAILABLE"
            else:
                refreshed = refresh_workspace_instance(
                    newer,
                    instance_id=instance_id,
                    actor_user_id=actor_id,
                    provider=ScenarioProvider("success", ProxmoxStatus.STOPPED),
                    timeout_seconds=8,
                )
                assert refreshed.proxmox_status == ProxmoxStatus.STOPPED
        with mysql_factory() as check:
            current = check.get(WorkspaceInstance, instance_id)
            assert current is not None
            newer_state["value"] = _mysql_observation_state(current)

    with mysql_factory() as older:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                older,
                instance_id=instance_id,
                actor_user_id=actor_id,
                provider=ScenarioProvider(older_result, ProxmoxStatus.RUNNING, before=run_newer),
                timeout_seconds=8,
            )
        if older_result == "success":
            assert error.value.code == "PROXMOX_REFRESH_SUPERSEDED"
        else:
            assert error.value.code == "PROXMOX_UNAVAILABLE"

    with mysql_factory() as check:
        current = check.get(WorkspaceInstance, instance_id)
        assert current is not None
        assert _mysql_observation_state(current) == newer_state["value"]
        assert current.observation_generation == 2
        assert current.observation_applied_generation == 2


def test_mysql_facade_binding_aba_is_discarded(mysql_factory):
    instance_id = _scheduler_seed(mysql_factory)
    with mysql_factory() as setup:
        actor_id = setup.scalar(select(User.id))
        assert actor_id is not None

    def run_binding_aba() -> None:
        with mysql_factory() as first:
            instance = first.get(WorkspaceInstance, instance_id)
            assert instance is not None
            instance.proxmox_vm_id = 101
            invalidate_observation_binding(instance)
            first.commit()
        with mysql_factory() as second:
            instance = second.get(WorkspaceInstance, instance_id)
            assert instance is not None
            instance.proxmox_vm_id = 100
            invalidate_observation_binding(instance)
            second.commit()

    class ScenarioProvider:
        def get_vm_status(self, **kwargs) -> ProxmoxVmSnapshot:
            del kwargs
            run_binding_aba()
            return replace(_snapshot(), status=ProxmoxStatus.STOPPED)

    with mysql_factory() as session:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                session,
                instance_id=instance_id,
                actor_user_id=actor_id,
                provider=ScenarioProvider(),
                timeout_seconds=8,
            )
        assert error.value.code == "PROXMOX_REFRESH_SUPERSEDED"

    with mysql_factory() as check:
        current = check.get(WorkspaceInstance, instance_id)
        assert current is not None
        assert current.proxmox_vm_id == 100
        assert current.observation_generation == 3
        assert current.observation_binding_revision == 2
        assert current.observation_applied_generation == 0
        assert current.observation_result is None
        assert current.proxmox_status_reason == "binding_changed"


@pytest.mark.parametrize("older", ["ADMIN", "ACQUIRE", "RELEASE", "GUACAMOLE", "BACKGROUND"])
@pytest.mark.parametrize("newer", ["ADMIN", "ACQUIRE", "RELEASE", "GUACAMOLE"])
def test_all_foreground_writers_supersede_an_inflight_result(mysql_factory, older, newer):
    instance_id = _scheduler_seed(mysql_factory)
    with mysql_factory() as first:
        instance = first.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id).with_for_update()
        )
        now = database_now(first)
        ticket = reserve_locked_observation(
            instance, now=now, timeout_seconds=10, trigger=older, provider_identity="mysql-provider"
        )
        first.commit()
    # Different connections reserve before the older connection completes.
    with mysql_factory() as second:
        instance = second.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id).with_for_update()
        )
        now = database_now(second)
        newer_ticket = reserve_locked_observation(
            instance, now=now, timeout_seconds=10, trigger=newer, provider_identity="mysql-provider"
        )
        second.commit()
        instance = second.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id).with_for_update()
        )
        assert complete_locked_observation(
            second,
            instance,
            newer_ticket,
            snapshot=replace(_snapshot(), collected_at=database_now(second)),
            received_at=database_now(second),
            current_provider_identity="mysql-provider",
        ).accepted
        second.commit()
    with mysql_factory() as first:
        instance = first.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id).with_for_update()
        )
        assert not complete_locked_observation(
            first,
            instance,
            ticket,
            failure_reason="provider_unavailable",
            received_at=database_now(first),
            current_provider_identity="mysql-provider",
        ).accepted
        first.commit()
        assert instance.observation_result == "SUCCESS"
        assert instance.observation_applied_generation == newer_ticket.generation


@pytest.mark.parametrize("trigger", ["ADMIN", "ACQUIRE", "RELEASE", "GUACAMOLE"])
def test_background_skips_each_unexpired_foreground_ticket(mysql_factory, trigger):
    instance_id = _scheduler_seed(mysql_factory)
    with mysql_factory() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        reserve_locked_observation(
            instance,
            now=database_now(session),
            timeout_seconds=10,
            trigger=trigger,
            provider_identity="mysql-provider",
        )
        session.commit()

    class NeverProvider:
        def get_vm_status(self, **kwargs):
            pytest.fail("background must not overlap a foreground ticket")

    with mysql_factory() as session:
        result = run_refresh_tick(
            session,
            NeverProvider(),
            settings=ProxmoxRefreshSettings(
                database_url=os.environ["FE01220_MYSQL_URL"],
                proxmox_background_refresh_enabled=True,
            ),
        )
        assert result.attempted == 0
        assert result.skipped["OBSERVATION_ACTIVE"] == 1


@pytest.mark.parametrize("advance", [7.999999, 8, 8.000001])
def test_deadline_boundary_and_later_durable_settlement(mysql_factory, advance):
    instance_id = _scheduler_seed(mysql_factory)
    clock = FakeClock()
    with mysql_factory() as session:
        clock.db = database_now(session)
    ticket = _pending(mysql_factory, instance_id, clock)
    clock.advance(advance)
    with mysql_factory() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        if advance < 8:
            assert complete_locked_observation(
                session,
                instance,
                ticket,
                snapshot=replace(_snapshot(), collected_at=clock.db),
                received_at=clock.db,
                monotonic_now=clock.elapsed,
                current_provider_identity="unit-provider",
            ).accepted
        else:
            assert settle_pending(session, expected_owner="a" * 64, now=clock.db) == "SETTLED"
            assert instance.proxmox_refresh_next_attempt_at > clock.db
        session.commit()


def test_binding_aba_and_repeated_expired_reclaim(mysql_factory):
    instance_id = _scheduler_seed(mysql_factory)
    clock = FakeClock()
    with mysql_factory() as session:
        clock.db = database_now(session)
    _pending(mysql_factory, instance_id, clock)
    with mysql_factory() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        original = instance.proxmox_vm_id
        instance.proxmox_vm_id = original + 1
        invalidate_observation_binding(instance)
        session.commit()
        instance.proxmox_vm_id = original
        invalidate_observation_binding(instance)
        session.commit()
    clock.advance(31)
    with mysql_factory() as session:
        assert (
            settle_pending(
                session, expected_owner="a" * 64, now=clock.db, recovery=True, exit_confirmed=True
            )
            == "SUPERSEDED"
        )
        session.commit()
        assert (
            settle_pending(
                session, expected_owner="a" * 64, now=clock.db, recovery=True, exit_confirmed=True
            )
            == "NO_PENDING"
        )
        assert session.get(WorkspaceInstance, instance_id).proxmox_refresh_failure_count == 0


def test_mysql_schema_defaults_and_scan_explain(mysql_factory):
    engine = mysql_factory.kw["bind"]
    columns = {item["name"]: item for item in inspect(engine).get_columns("workspace_instances")}
    for name in (
        "observation_generation",
        "observation_applied_generation",
        "observation_binding_revision",
        "observation_settled_generation",
    ):
        assert columns[name]["nullable"] is False
        assert str(columns[name]["default"]).strip("'") == "0"
    control_columns = {
        item["name"]: item for item in inspect(engine).get_columns("proxmox_refresh_control")
    }
    assert "TINYINT" in str(control_columns["id"]["type"])
    assert all(
        "pending_" + name in control_columns
        for name in (
            "instance_id",
            "generation",
            "owner_hash",
            "binding_revision",
            "binding_hash",
            "deadline",
        )
    )
    with mysql_factory() as session:
        control = session.get(ProxmoxRefreshControl, 1)
        assert control.enabled is False
        plan = (
            session.execute(
                text(
                    "EXPLAIN SELECT id FROM workspace_instances "
                    "WHERE status='AVAILABLE' AND reuse_status='READY' ORDER BY id LIMIT 50"
                )
            )
            .mappings()
            .all()
        )
        assert any(
            "ix_workspace_instances_refresh_scan" in str(row.get("possible_keys"))
            or row.get("key") == "ix_workspace_instances_refresh_scan"
            for row in plan
        )


class CrashProvider:
    def get_vm_status(self, **kwargs):
        os._exit(91)


def _crash_claim_process(raw):
    engine = create_engine(raw, isolation_level="READ COMMITTED")

    with Session(engine, expire_on_commit=False) as session:
        run_refresh_tick(
            session,
            CrashProvider(),
            settings=ProxmoxRefreshSettings(
                database_url=raw, proxmox_background_refresh_enabled=True
            ),
        )


def _settle_process(raw, owner, now, barrier, output):
    engine = create_engine(raw, isolation_level="READ COMMITTED")
    barrier.wait(10)
    with Session(engine, expire_on_commit=False) as session:
        result = settle_pending(
            session,
            expected_owner=owner,
            now=now,
            recovery=True,
            exit_confirmed=True,
            current_provider_identity=provider_identity(CrashProvider()),
        )
        session.commit()
        output.put(result)
    engine.dispose()


def test_process_crash_and_two_reclaimers_settle_exactly_once(mysql_factory):
    instance_id = _scheduler_seed(mysql_factory)
    raw = os.environ["FE01220_MYSQL_URL"]
    context = multiprocessing.get_context("spawn")
    crashed = context.Process(target=_crash_claim_process, args=(raw,))
    crashed.start()
    crashed.join(20)
    if crashed.is_alive():
        crashed.kill()
        crashed.join(5)
        pytest.fail("crash fixture exceeded bounded lifetime")
    assert crashed.exitcode == 91
    with mysql_factory() as session:
        control = session.get(ProxmoxRefreshControl, 1)
        instance = session.get(WorkspaceInstance, instance_id)
        assert control.pending_instance_id == instance_id
        assert instance is not None
        assert control.claim_until is not None
        assert instance.proxmox_refresh_claim_until is not None
        owner = control.owner_hash
        now = max(control.claim_until, instance.proxmox_refresh_claim_until) + timedelta(
            microseconds=1
        )
    barrier, output = context.Barrier(2), context.Queue()
    workers = [
        context.Process(target=_settle_process, args=(raw, owner, now, barrier, output))
        for _ in range(2)
    ]
    try:
        for worker in workers:
            worker.start()
        results = [output.get(timeout=20) for _ in workers]
        for worker in workers:
            worker.join(5)
            assert worker.exitcode == 0
        assert sorted(results) == ["NO_PENDING", "SETTLED"]
        with mysql_factory() as session:
            instance = session.get(WorkspaceInstance, instance_id)
            assert instance.proxmox_refresh_failure_count == 1
            assert instance.proxmox_refresh_next_attempt_at > now
            assert session.get(ProxmoxRefreshControl, 1).consecutive_failures == 1
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join(5)


def test_settlement_rollback_and_clock_block_do_not_lose_pending(mysql_factory):
    instance_id = _scheduler_seed(mysql_factory)
    clock = FakeClock()
    with mysql_factory() as session:
        clock.db = database_now(session)
    _pending(mysql_factory, instance_id, clock)
    clock.advance(8)
    with mysql_factory() as session:
        assert settle_pending(session, expected_owner="a" * 64, now=clock.db) == "SETTLED"
        session.rollback()  # injected commit-before failure
    with mysql_factory() as session:
        control = session.get(ProxmoxRefreshControl, 1)
        assert control.pending_instance_id == instance_id
        assert session.get(WorkspaceInstance, instance_id).proxmox_refresh_failure_count == 0
        control.time_block = True
        session.commit()
        assert settle_pending(session, expected_owner="a" * 64, now=clock.db) == "TIME_BLOCKED"
        control.time_block = False  # explicit test-only clock confirmation
        session.commit()
        assert settle_pending(session, expected_owner="a" * 64, now=clock.db) == "SETTLED"
        session.commit()
        assert session.get(WorkspaceInstance, instance_id).proxmox_refresh_failure_count == 1
