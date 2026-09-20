"""S2 regressions adapted from the fixed-fa9f480 independent counterexamples."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from test_fe012_availability_summary import _dispose_factory, _factory, _seed_pool

from app.db.models import RemoteEnvironment, RemoteEnvironmentStatus, WorkspaceInstanceStatus
from app.workspaces.resource_evaluator import (
    ResourceMemberEvaluation,
    _availability_summary,
    evaluate_remote_environment,
)


@pytest.mark.parametrize(
    ("other_reason", "other_observation", "expected", "counts"),
    [
        ((), "FRESH_RUNNING", "AVAILABLE", (1, 0, 1)),
        (("INSTANCE_PROXMOX_STALE",), "PENDING_UPDATE", "PENDING_UPDATE", (0, 1, 1)),
    ],
)
def test_busy_member_does_not_override_mixed_pool(
    other_reason, other_observation, expected, counts
) -> None:
    members = (
        ResourceMemberEvaluation(uuid4(), False, ("INSTANCE_NOT_AVAILABLE",), "FRESH_RUNNING"),
        ResourceMemberEvaluation(uuid4(), not other_reason, other_reason, other_observation),
    )
    summary = _availability_summary(
        environment=RemoteEnvironment(status=RemoteEnvironmentStatus.ENABLED),
        reasons=("INSTANCE_NOT_AVAILABLE", *other_reason),
        members=members,
    )
    assert (
        summary.capacity_confirmed_available,
        summary.capacity_unknown,
        summary.capacity_unavailable,
    ) == counts
    assert summary.state == expected


@pytest.mark.parametrize(
    ("bad_member", "environment_status", "pool_enabled", "expected", "counts", "requestable"),
    [
        (
            {"status": WorkspaceInstanceStatus.MAINTENANCE},
            "ENABLED",
            True,
            "AVAILABLE",
            (1, 0, 1),
            True,
        ),
        ({"guacamole_connection_id": None}, "ENABLED", True, "AVAILABLE", (1, 0, 1), True),
        ({}, "DISABLED", True, "DISABLED", (0, 0, 2), False),
        ({}, "ENABLED", False, "CONFIGURATION_ERROR", (0, 0, 2), False),
    ],
)
def test_evaluator_scopes_member_and_environment_gates(
    monkeypatch, bad_member, environment_status, pool_enabled, expected, counts, requestable
) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids", lambda *_args: set()
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12)
    try:
        with factory() as session:
            environment, _members = _seed_pool(
                session,
                now=now,
                instance_overrides=[{}, bad_member],
                environment_status=RemoteEnvironmentStatus(environment_status),
                pool_enabled=pool_enabled,
            )
            evaluation = evaluate_remote_environment(session, environment.id, now=now)
            assert evaluation.requestable is requestable
            summary = evaluation.availability_summary
            assert summary.state == expected
            assert (
                summary.capacity_confirmed_available,
                summary.capacity_unknown,
                summary.capacity_unavailable,
            ) == counts
    finally:
        _dispose_factory(factory)


def test_blocked_failed_member_does_not_turn_unknown_member_into_check_failed(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids", lambda *_args: set()
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12)
    try:
        with factory() as session:
            environment, _members = _seed_pool(
                session,
                now=now,
                instance_overrides=[
                    {
                        "status": WorkspaceInstanceStatus.MAINTENANCE,
                        "observation_result": "FAILURE",
                    },
                    {"proxmox_last_synced_at": now - timedelta(hours=1)},
                ],
            )
            evaluation = evaluate_remote_environment(session, environment.id, now=now)
            assert evaluation.requestable is False
            assert evaluation.availability_summary.state == "PENDING_UPDATE"
            assert evaluation.availability_summary.observation_state == "MIXED"
    finally:
        _dispose_factory(factory)
