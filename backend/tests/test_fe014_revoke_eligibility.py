"""Local revoke writer -> eligibility/aggregate consumption, never company I/O."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql import Select
from test_proxmox_adapter import _seed
from test_proxmox_adapter import proxmox_db as _proxmox_db

from app.core.config import Settings
from app.db.models import (
    GuacamoleLaunchClaim,
    GuacamoleRevokeOutbox,
    ProxmoxRefreshControl,
    RemoteEnvironment,
    RemoteSession,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    utcnow,
)
from app.guacamole.provider import FakeGuacamoleProvider
from app.tasks.guacamole_revoke import run_revoke_once
from app.tasks.proxmox_refresh_scheduler import coverage_metrics, eligibility_reason

proxmox_db = _proxmox_db


def seed(factory, *, pool=False):
    def unique_binding(**kwargs):
        kwargs["proxmox_node"] = "synthetic-node-" + uuid4().hex
        return WorkspaceInstance(**kwargs)

    with patch("test_proxmox_adapter.WorkspaceInstance", side_effect=unique_binding):
        operator, _, instance = _seed(factory)
    now = utcnow()
    with factory() as session:
        row = session.get(WorkspaceInstance, instance.id)
        row.guacamole_connection_id = "synthetic-connection-" + uuid4().hex
        env = session.get(RemoteEnvironment, row.dedicated_environment_id)
        if pool:
            group = WorkspacePool(
                name="synthetic-pool-" + uuid4().hex, enabled=True, compatibility_key="same"
            )
            session.add(group)
            session.flush()
            env.workspace_policy = WorkspacePolicy.POOL
            env.workspace_pool_id = group.id
            row.dedicated_environment_id = None
            row.pool_id = group.id
            row.compatibility_key = "same"
        lease = WorkspaceLease(
            workspace_instance_id=row.id,
            remote_environment_id=env.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=now,
            expected_end_at=now,
            release_generation=3,
        )
        session.add(lease)
        if session.get(ProxmoxRefreshControl, 1) is None:
            session.add(ProxmoxRefreshControl(id=1, enabled=True))
        session.commit()
        return row.id, lease.id


def enqueue(factory, lease_id, *, status="READY", required=True, generation=3):
    with factory() as session:
        row = GuacamoleRevokeOutbox(
            lease_id=lease_id,
            launch_reference="synthetic-launch:" + uuid4().hex,
            reason="LEASE_RELEASED",
            status=status,
            next_attempt_at=utcnow() - timedelta(seconds=1),
            required_for_release=required,
            release_generation=generation,
        )
        session.add(row)
        session.commit()
        return row.id


def writer_success(factory, lease_id):
    command_id = enqueue(factory, lease_id)
    calls = []
    with factory() as session:

        class Provider(FakeGuacamoleProvider):
            def revoke(self, **kwargs):
                assert not session.in_transaction()
                calls.append(kwargs)
                return super().revoke(**kwargs)

        row = run_revoke_once(
            session, Provider(), settings=Settings(database_url=SecretStr("sqlite:///synthetic"))
        )
        assert row.id == command_id
    with factory() as session:
        row = session.get(GuacamoleRevokeOutbox, command_id)
        # Independent reader expectation from the frozen status contract.
        assert row.status == "SUCCEEDED"
        assert row.delivered_at is not None
        assert row.lease_owner is None and row.lease_expires_at is None
    assert len(calls) == 1
    return command_id


def sets(factory):
    with factory() as session:
        now = utcnow()
        instances = list(session.scalars(select(WorkspaceInstance)))
        reasons = {row.id: eligibility_reason(session, row, now) for row in instances}
        original = session.execute
        captured = []

        def capture(statement, *args, **kwargs):
            if isinstance(statement, Select) and "eligible" in statement.selected_columns:
                captured.append((statement, args, kwargs))
            return original(statement, *args, **kwargs)

        with patch.object(session, "execute", side_effect=capture):
            metrics = coverage_metrics(session, now)
        assert len(captured) == 1
        statement, args, kwargs = captured[0]
        # Consume the ACTUAL aggregate query's filters and bound parameters,
        # retaining identities so equal totals cannot conceal swapped sets.
        covered = set(
            original(
                statement.with_only_columns(WorkspaceInstance.id, maintain_column_froms=True),
                *args,
                **kwargs,
            ).scalars()
        )
        eligible = {key for key, reason in reasons.items() if reason is None}
        assert metrics["eligible"] == len(covered)
        return eligible, covered, reasons


def assert_sets(factory, expected):
    eligible, covered, _ = sets(factory)
    assert eligible == covered == set(expected)


def test_real_successful_writer_history_is_accepted_by_both_consumers(proxmox_db):
    instance_id, lease_id = seed(proxmox_db)
    writer_success(proxmox_db, lease_id)
    assert_sets(proxmox_db, {instance_id})


def test_multiple_real_success_histories_do_not_block_or_swap_eligible_set(proxmox_db):
    first, lease_id = seed(proxmox_db)
    second, _ = seed(proxmox_db)
    for _ in range(3):
        writer_success(proxmox_db, lease_id)
    assert_sets(proxmox_db, {first, second})


@pytest.mark.parametrize(
    "state",
    [
        "READY",
        "IN_FLIGHT",
        "RETRYABLE",
        "DEAD_LETTER",
        "FAILED",
        "UNKNOWN",
        "DELIVERED",
        "",
        "succeeded",
        "Succeeded",
        "SUCCEEDED ",
        "SÚCCEEDED",
    ],
)
def test_success_mixed_with_current_non_success_still_blocks(proxmox_db, state):
    _, lease_id = seed(proxmox_db)
    writer_success(proxmox_db, lease_id)
    enqueue(proxmox_db, lease_id, status=state)
    eligible, covered, reasons = sets(proxmox_db)
    assert eligible == covered == set()
    assert set(reasons.values()) == {"REVOKE_PENDING"}


@pytest.mark.parametrize("required,generation", [(False, 3), (True, 2), (False, 2), (True, None)])
def test_non_required_and_old_or_unbound_generation_preserve_boundary(
    proxmox_db, required, generation
):
    instance_id, lease_id = seed(proxmox_db)
    writer_success(proxmox_db, lease_id)
    enqueue(proxmox_db, lease_id, status="DEAD_LETTER", required=required, generation=generation)
    assert_sets(proxmox_db, {instance_id})


def test_null_status_is_unreachable_in_actual_declared_fixture_schema(proxmox_db):
    instance_id, lease_id = seed(proxmox_db)
    row_id = writer_success(proxmox_db, lease_id)
    assert GuacamoleRevokeOutbox.__table__.c.status.nullable is False
    with proxmox_db() as session:
        with pytest.raises(IntegrityError):
            session.execute(
                update(GuacamoleRevokeOutbox)
                .where(GuacamoleRevokeOutbox.id == row_id)
                .values(status=None)
            )
            session.commit()
        session.rollback()
        assert session.get(GuacamoleRevokeOutbox, row_id).status == "SUCCEEDED"
    assert_sets(proxmox_db, {instance_id})


@pytest.mark.parametrize("activity", ["lease", "slot", "session", "claim", "unknown_claim"])
def test_success_does_not_bypass_activity_or_later_unknown_integrity(proxmox_db, activity):
    instance_id, lease_id = seed(proxmox_db)
    writer_success(proxmox_db, lease_id)
    with proxmox_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        if activity == "lease":
            lease.status = WorkspaceLeaseStatus.IN_USE
        elif activity == "slot":
            session.add(WorkspaceLeaseSlot(workspace_instance_id=instance_id, lease_id=lease_id))
        elif activity == "session":
            session.add(RemoteSession(lease_id=lease_id, guacamole_session_id="synthetic-session"))
        else:
            session.add(
                GuacamoleLaunchClaim(
                    lease_id=lease_id,
                    launch_reference="synthetic-launch",
                    redeem_attempt_id=uuid4(),
                    operation="CONNECT",
                    state="COMMITTED" if activity == "claim" else "UNKNOWN",
                    claim_expires_at=utcnow() + timedelta(seconds=30),
                )
            )
        session.commit()
    eligible, covered, reasons = sets(proxmox_db)
    assert eligible == covered == set()
    if activity == "unknown_claim":
        assert reasons[instance_id] == "UNKNOWN_ACTIVITY_STATE"


@pytest.mark.parametrize("pool", [False, True])
@pytest.mark.parametrize(
    "broken", ["wrong_environment", "wrong_policy", "missing_environment", "missing_user"]
)
def test_success_does_not_bypass_historical_lease_reference_integrity(proxmox_db, pool, broken):
    instance_id, lease_id = seed(proxmox_db, pool=pool)
    writer_success(proxmox_db, lease_id)
    _, other_lease = seed(proxmox_db, pool=not pool if broken == "wrong_policy" else pool)
    with proxmox_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        other = session.get(WorkspaceLease, other_lease)
        if broken in ["wrong_environment", "wrong_policy"]:
            lease.remote_environment_id = other.remote_environment_id
        elif broken == "missing_environment":
            lease.remote_environment_id = uuid4()
        else:
            lease.user_id = uuid4()
        session.commit()
    eligible, covered, reasons = sets(proxmox_db)
    assert reasons[instance_id] == "BROKEN_ACTIVITY_REFERENCE"
    assert instance_id not in eligible and instance_id not in covered
    assert eligible == covered


@pytest.mark.parametrize("pool", [False, True])
def test_success_with_valid_historical_references_is_accepted(proxmox_db, pool):
    instance_id, lease_id = seed(proxmox_db, pool=pool)
    writer_success(proxmox_db, lease_id)
    assert_sets(proxmox_db, {instance_id})


def test_pool_historical_environment_may_differ_but_must_keep_same_pool_policy(proxmox_db):
    instance_id, lease_id = seed(proxmox_db, pool=True)
    writer_success(proxmox_db, lease_id)
    with proxmox_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        current = session.get(RemoteEnvironment, lease.remote_environment_id)
        historical = RemoteEnvironment(
            hospital_id=current.hospital_id,
            name="synthetic-historical-" + uuid4().hex,
            environment_type=current.environment_type,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=current.workspace_pool_id,
            status=current.status,
        )
        session.add(historical)
        session.flush()
        lease.remote_environment_id = historical.id
        session.commit()
    assert_sets(proxmox_db, {instance_id})


def test_coverage_query_count_stays_fixed_when_instance_count_increases(proxmox_db):
    def query_count():
        with proxmox_db() as session:
            original = session.execute
            with patch.object(session, "execute", wraps=original) as calls:
                metrics = coverage_metrics(session, utcnow())
            return calls.call_count, metrics["eligible"]

    seed(proxmox_db)
    one = query_count()
    for _ in range(3):
        seed(proxmox_db)
    four = query_count()
    assert one[0] == four[0] == 3
    assert one[1] == 1 and four[1] == 4
