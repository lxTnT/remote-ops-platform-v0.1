from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, literal, select
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Session
from sqlalchemy.sql.dml import Update

from app.db.base import Base
from app.db.models import AuditLog, ProxmoxRefreshControl

NOW = datetime(2026, 10, 4, tzinfo=timezone.utc)
FIELDS = {
    "mode": "ACTIVE",
    "round_duration_ms": 100,
    "eligible_count": 1,
    "stale_count": 0,
    "last_background_success_at": None,
    "last_background_failure_at": None,
    "error_code": "NONE",
    "attempted": 1,
    "succeeded": 1,
    "failed": 0,
    "discarded": 0,
    "duplicate": 0,
}


def runtime():
    from app.proxmox import runtime_status

    return runtime_status


def row(**changes):
    values = dict(
        enabled=True,
        time_block=False,
        owner_hash=None,
        claim_until=None,
        heartbeat_at=None,
        circuit_until=None,
        pending_instance_id=None,
        pending_generation=None,
        pending_owner_hash=None,
        pending_binding_revision=None,
        pending_binding_hash=None,
        pending_deadline=None,
        runtime_reported_at=NOW,
        runtime_capability_enabled=True,
        runtime_report_version=1,
        runtime_report=dict(FIELDS),
    )
    values.update(changes)
    return values


def projected(**changes):
    return runtime().project_status(row(**changes), NOW)


@pytest.mark.parametrize(
    "changes,state,reason",
    [
        ({"owner_hash": "bad"}, "PROTECTED", "STATE_INCONSISTENT"),
        ({"enabled": False, "owner_hash": "bad"}, "DRAIN_BLOCKED", "STATE_INCONSISTENT"),
        (
            {"enabled": False, "owner_hash": "a" * 64, "claim_until": NOW + timedelta(seconds=20)},
            "DRAINING",
            "DRAIN_IN_PROGRESS",
        ),
        (
            {"enabled": False, "runtime_report": {"bad": "secret"}},
            "STOPPED",
            "OPERATIONS_OR_PROTECTION_STOPPED",
        ),
        ({"time_block": True, "runtime_report": None}, "PROTECTED", "TIME_BLOCK"),
        ({"circuit_until": NOW + timedelta(seconds=5)}, "PROTECTED", "CIRCUIT_OPEN"),
        ({"runtime_report": None}, "UNAVAILABLE", "NO_RUNTIME_REPORT"),
        ({"runtime_report_version": True}, "UNAVAILABLE", "NO_RUNTIME_REPORT"),
        (
            {"runtime_report_version": 2, "runtime_report": {}},
            "UNAVAILABLE",
            "REPORT_VERSION_UNSUPPORTED",
        ),
        ({"runtime_reported_at": NOW + timedelta(seconds=3)}, "PROTECTED", "TIME_INVALID"),
        ({"runtime_reported_at": NOW - timedelta(seconds=46)}, "UNAVAILABLE", "HEARTBEAT_STALE"),
        ({"runtime_capability_enabled": False}, "UNAVAILABLE", "CAPABILITY_DISABLED"),
        ({"runtime_report": {**FIELDS, "mode": "PROTECTED"}}, "PROTECTED", "STATE_INCONSISTENT"),
        ({"runtime_report": {**FIELDS, "mode": "STOPPED"}}, "UNAVAILABLE", "NO_RUNTIME_REPORT"),
        ({"runtime_report": {**FIELDS, "mode": "ERROR"}}, "DEGRADED", "METRICS_UNAVAILABLE"),
        ({"runtime_report": {**FIELDS, "failed": 1}}, "DEGRADED", "REFRESH_FAILED"),
        ({"runtime_report": {**FIELDS, "stale_count": 1}}, "DEGRADED", "SNAPSHOT_STALE"),
        ({"runtime_report": {**FIELDS, "eligible_count": 0}}, "WAITING", "NO_ELIGIBLE_TARGET"),
        ({"runtime_report": {**FIELDS, "mode": "BUSY"}}, "WAITING", "WAITING_SCHEDULE"),
        ({}, "RUNNING", "NONE"),
    ],
)
def test_ordered_projection(changes, state, reason):
    result = projected(**changes)
    assert (result["state"], result["reason_code"]) == (state, reason)
    assert result["target_seconds"] == 300 and result["snapshot_ttl_seconds"] == 900
    assert "mode" not in result and "owner_hash" not in result


@pytest.mark.parametrize(
    "bad",
    [
        {**FIELDS, "eligible_count": True},
        {**FIELDS, "stale_count": 2},
        {**FIELDS, "mode": "SECRET"},
        {**FIELDS, "error_code": "secret-token"},
        {**FIELDS, "extra": "secret"},
        {**FIELDS, "round_duration_ms": -1},
    ],
)
def test_invalid_reports_hide_all_derived_fields(bad):
    result = projected(runtime_report=bad)
    assert result["reason_code"] == "NO_RUNTIME_REPORT"
    assert result["eligible_count"] is None and result["capability_reported"] is None
    assert result["report_at"] is None and result["report_fresh"] is False


@pytest.mark.parametrize("age,fresh", [(45, True), (45.001, False), (-2, True), (-2.001, False)])
def test_report_time_boundaries(age, fresh):
    result = projected(runtime_reported_at=NOW - timedelta(seconds=age))
    assert result["report_fresh"] is fresh


def test_idle_does_not_clear_failure_but_later_success_does():
    failure = (NOW - timedelta(seconds=2)).isoformat()
    report = {**FIELDS, "mode": "IDLE", "last_background_failure_at": failure}
    assert projected(runtime_report=report)["reason_code"] == "REFRESH_FAILED"
    report["last_background_success_at"] = failure
    assert projected(runtime_report=report)["reason_code"] == "REFRESH_FAILED"
    report["last_background_success_at"] = (NOW - timedelta(seconds=1)).isoformat()
    assert projected(runtime_report=report)["reason_code"] == "WAITING_SCHEDULE"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(ProxmoxRefreshControl(id=1, enabled=False))
        session.commit()
    monkeypatch.setattr(
        runtime(),
        "utc_expression",
        lambda _dialect: literal(NOW.replace(tzinfo=None), type_=DATETIME(fsp=6)),
    )
    try:
        yield engine
    finally:
        engine.dispose()


def test_four_nullable_columns_present():
    names = {
        "runtime_reported_at",
        "runtime_capability_enabled",
        "runtime_report_version",
        "runtime_report",
    }
    assert names <= set(ProxmoxRefreshControl.__table__.c.keys())
    assert all(ProxmoxRefreshControl.__table__.c[n].nullable for n in names)
    assert all(ProxmoxRefreshControl.__table__.c[n].server_default is None for n in names)


def test_first_write_old_fields_and_equal_conflict(db):
    r = runtime()
    observation = r.RuntimeObservation(sample_at=NOW)
    with Session(db) as session:
        assert r.write_report(session, observation, True, dict(FIELDS))
        current = session.get(ProxmoxRefreshControl, 1)
        assert current.enabled is False and current.heartbeat_at is None
        assert r.write_report(session, observation, True, dict(FIELDS))
        assert not r.write_report(session, observation, True, {**FIELDS, "attempted": 0})
        assert not r.write_report(
            session, r.RuntimeObservation(sample_at=NOW - timedelta(seconds=1)), True, dict(FIELDS)
        )


def test_missing_row_future_and_unknown_commit_do_not_write(db):
    r = runtime()
    with Session(db) as session:
        assert not r.write_report(
            session, r.RuntimeObservation(sample_at=NOW + timedelta(seconds=3)), True, dict(FIELDS)
        )
        assert not r.write_report(
            session,
            r.RuntimeObservation(sample_at=NOW + timedelta(microseconds=1)),
            True,
            dict(FIELDS),
        )
        assert not r.write_report(
            session, r.RuntimeObservation(sample_at=NOW, outcome_known=False), True, dict(FIELDS)
        )
        session.delete(session.get(ProxmoxRefreshControl, 1))
        session.commit()
        assert not r.write_report(session, r.RuntimeObservation(sample_at=NOW), True, dict(FIELDS))
        assert session.scalar(select(ProxmoxRefreshControl.id)) is None


def test_commit_only_events_no_discarded_and_no_orm_references(db):
    r = runtime()
    observation = r.RuntimeObservation()
    with Session(db) as session, r.observe_transactions(session, observation):
        with session.begin():
            session.add(
                AuditLog(
                    action="PROXMOX_STATUS_REFRESHED",
                    object_type="WORKSPACE_INSTANCE",
                    result="SUCCESS",
                    change_summary={"trigger": "BACKGROUND"},
                    occurred_at=NOW.replace(tzinfo=None),
                )
            )
            session.flush()
            assert observation.committed_success_at is None
        assert observation.committed_success_at == NOW
        with session.begin():
            session.add(
                AuditLog(
                    action="PROXMOX_STATUS_REFRESH_FAILED",
                    object_type="WORKSPACE_INSTANCE",
                    result="DISCARDED",
                    change_summary={"trigger": "BACKGROUND"},
                    occurred_at=NOW.replace(tzinfo=None),
                )
            )
        assert observation.committed_failure_at is None
        assert not any(isinstance(v, (Session, AuditLog)) for v in vars(observation).values())


def test_commit_exception_never_confirms_event(db):
    r = runtime()
    observation = r.RuntimeObservation()
    with Session(db) as session, r.observe_transactions(session, observation):

        def fail(_session):
            raise RuntimeError("SYNTHETIC_COMMIT_SECRET")

        event.listen(session, "before_commit", fail)
        with pytest.raises(RuntimeError), session.begin():
            session.add(
                AuditLog(
                    action="PROXMOX_STATUS_REFRESHED",
                    object_type="WORKSPACE_INSTANCE",
                    result="SUCCESS",
                    change_summary={"trigger": "BACKGROUND"},
                )
            )
        assert observation.committed_success_at is None
        assert observation.outcome_known is False


@pytest.mark.parametrize(
    "change",
    [
        "runtime_reported_at",
        "runtime_capability_enabled",
        "runtime_report_version",
        "runtime_report",
    ],
)
def test_all_four_old_columns_are_in_update_cas(db, change, monkeypatch):
    r = runtime()
    monkeypatch.setattr(
        r,
        "utc_expression",
        lambda _d: literal(
            (NOW + timedelta(seconds=2)).replace(tzinfo=None), type_=DATETIME(fsp=6)
        ),
    )
    with Session(db) as session:
        assert r.write_report(session, r.RuntimeObservation(sample_at=NOW), True, dict(FIELDS))
        original = session.execute
        updates = []

        def interleave(statement, *args, **kwargs):
            if isinstance(statement, Update):
                updates.append(statement)
                values = {
                    "runtime_reported_at": NOW.replace(tzinfo=None) - timedelta(seconds=1),
                    "runtime_capability_enabled": False,
                    "runtime_report_version": 2,
                    "runtime_report": {**FIELDS, "attempted": 0},
                }
                session.connection().execute(
                    ProxmoxRefreshControl.__table__.update()
                    .where(ProxmoxRefreshControl.id == 1)
                    .values(**{change: values[change]})
                )
            return original(statement, *args, **kwargs)

        monkeypatch.setattr(session, "execute", interleave)
        assert not r.write_report(
            session, r.RuntimeObservation(sample_at=NOW + timedelta(seconds=1)), True, dict(FIELDS)
        )
        assert len(updates) == 1


def test_json_null_is_distinct_from_sql_null_in_cas(db):
    from sqlalchemy import text

    r = runtime()
    with Session(db) as session:
        session.execute(text("UPDATE proxmox_refresh_control SET runtime_report='null' WHERE id=1"))
        session.commit()
        assert r.write_report(session, r.RuntimeObservation(sample_at=NOW), True, dict(FIELDS))


def test_merge_times_monotonically_and_preserve_old_failure(db, monkeypatch):
    r = runtime()
    monkeypatch.setattr(
        r,
        "utc_expression",
        lambda _d: literal(
            (NOW + timedelta(seconds=2)).replace(tzinfo=None), type_=DATETIME(fsp=6)
        ),
    )
    with Session(db) as session:
        first = r.RuntimeObservation(sample_at=NOW, committed_failure_at=NOW - timedelta(seconds=2))
        assert r.write_report(session, first, True, dict(FIELDS))
        second = r.RuntimeObservation(
            sample_at=NOW + timedelta(seconds=1), committed_success_at=NOW - timedelta(seconds=1)
        )
        assert r.write_report(session, second, True, dict(FIELDS))
        current = session.get(ProxmoxRefreshControl, 1).runtime_report
        assert current["last_background_failure_at"] == r.iso(NOW - timedelta(seconds=2))
        assert current["last_background_success_at"] == r.iso(NOW - timedelta(seconds=1))


@pytest.mark.parametrize(
    "event_time",
    [
        "bad",
        "2026-10-04T00:00:00",
        7,
        "2026-10-04T08:00:00+08:00",
        "2026-10-04T00:00:03Z",
        "",
        False,
        0,
        [],
        {},
    ],
)
def test_invalid_event_times_are_protected(event_time):
    result = projected(runtime_report={**FIELDS, "last_background_success_at": event_time})
    assert result["state"] == "PROTECTED" and result["reason_code"] == "TIME_INVALID"
    assert result["last_success_at"] is None and result["report_fresh"] is False


@pytest.mark.parametrize("mode", [[], {}, 7, None])
def test_non_string_mode_is_invalid_not_server_error(mode):
    assert projected(runtime_report={**FIELDS, "mode": mode})["reason_code"] == "NO_RUNTIME_REPORT"


def test_stopped_bad_future_report_and_expired_pending_safety():
    from uuid import UUID

    assert (
        projected(enabled=False, runtime_reported_at=NOW + timedelta(seconds=90))["state"]
        == "STOPPED"
    )
    values = dict(
        enabled=False,
        owner_hash="a" * 64,
        claim_until=NOW + timedelta(seconds=15),
        pending_instance_id=UUID(int=1),
        pending_generation=1,
        pending_binding_revision=1,
        pending_owner_hash="a" * 64,
        pending_binding_hash="b" * 64,
        pending_deadline=NOW - timedelta(seconds=3),
    )
    result = projected(**values)
    assert (result["state"], result["reason_code"]) == ("DRAIN_BLOCKED", "DRAIN_TIMEOUT")


@pytest.mark.parametrize(
    "field",
    list(
        FIELDS.keys()
        - {
            "mode",
            "error_code",
            "round_duration_ms",
            "last_background_success_at",
            "last_background_failure_at",
        }
    ),
)
def test_each_required_count_unknown_is_metrics_unavailable(field):
    assert projected(runtime_report={**FIELDS, field: None})["reason_code"] == "METRICS_UNAVAILABLE"


@pytest.mark.parametrize("error", ["TIME_BLOCK", "CIRCUIT_OPEN", "STATE_INCONSISTENT"])
def test_internal_error_protection_never_green(error):
    result = projected(runtime_report={**FIELDS, "error_code": error})
    assert (result["state"], result["reason_code"]) == ("PROTECTED", error)


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("DISABLED", "NO_RUNTIME_REPORT"),
        ("BACKOFF", "REFRESH_FAILED"),
        ("IDLE", "WAITING_SCHEDULE"),
    ],
)
def test_remaining_valid_modes(mode, reason):
    assert projected(runtime_report={**FIELDS, "mode": mode})["reason_code"] == reason


def test_control_future_time_is_independent_of_bad_report_and_report_nulls():
    result = projected(heartbeat_at=NOW + timedelta(seconds=3), runtime_report={})
    assert result["reason_code"] == "TIME_INVALID"
    assert projected(runtime_reported_at=None)["reason_code"] == "NO_RUNTIME_REPORT"
    assert projected(runtime_capability_enabled=None)["reason_code"] == "NO_RUNTIME_REPORT"


def test_mysql_cas_uses_binary_json_and_null_safe_comparison(db, monkeypatch):
    from sqlalchemy.dialects.mysql import dialect

    r = runtime()
    with Session(db) as session:
        original = session.execute
        statements = []

        def observe(statement, *args, **kwargs):
            if isinstance(statement, Update):
                statements.append(str(statement.compile(dialect=dialect())))
            return original(statement, *args, **kwargs)

        monkeypatch.setattr(session, "execute", observe)
        assert r.write_report(session, r.RuntimeObservation(sample_at=NOW), True, dict(FIELDS))
        assert "AS BINARY" in statements[0] and "<=>" in statements[0]


@pytest.mark.parametrize("version", [None, 2, 0, -1, True, False, 1.0, "1", "unknown"])
def test_old_event_source_requires_exact_nonbool_v1(db, monkeypatch, version):
    r = runtime()
    old = {
        **FIELDS,
        "last_background_success_at": r.iso(NOW - timedelta(seconds=1)),
        "last_background_failure_at": r.iso(NOW - timedelta(seconds=1)),
    }
    with Session(db) as session:
        physical_version = int(version) if isinstance(version, (bool, float)) else version
        session.execute(
            ProxmoxRefreshControl.__table__.update().values(
                enabled=True,
                runtime_reported_at=(NOW - timedelta(seconds=4)).replace(tzinfo=None),
                runtime_report_version=physical_version,
                runtime_capability_enabled=True,
                runtime_report=old,
            )
        )
        session.commit()
        execute = session.execute

        def old_snapshot(statement, *args, **kwargs):
            result = execute(statement, *args, **kwargs)
            if getattr(statement, "is_select", False):
                snapshot = dict(result.mappings().one())
                snapshot["runtime_report_version"] = version

                class Snapshot:
                    def mappings(self):
                        return self

                    def one_or_none(self):
                        return snapshot

                return Snapshot()
            return result

        # SQLite INTEGER affinities normalize bool/1.0/numeric text. Keep the raw
        # reflected boundary shape for those type negatives, while executing the real CAS.
        with monkeypatch.context() as boundary:
            boundary.setattr(session, "execute", old_snapshot)
            assert r.write_report(
                session,
                r.RuntimeObservation(
                    sample_at=NOW - timedelta(seconds=2),
                    committed_failure_at=NOW - timedelta(seconds=3),
                ),
                True,
                dict(FIELDS),
            )
        snapshot = session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one()
        stored = snapshot["runtime_report"]
        assert stored["last_background_success_at"] is None
        assert stored["last_background_failure_at"] == r.iso(NOW - timedelta(seconds=3))
        projected = r.project_status(snapshot, NOW)
        assert (projected["state"], projected["reason_code"]) == ("DEGRADED", "REFRESH_FAILED")


def test_valid_v1_stale_history_failure_idle_and_later_confirmed_success(db):
    r = runtime()
    previous_success = NOW - timedelta(seconds=104)
    previous_failure = NOW - timedelta(seconds=103)
    old = {
        **FIELDS,
        "last_background_success_at": r.iso(previous_success),
        "last_background_failure_at": r.iso(previous_failure),
    }
    with Session(db) as session:
        session.execute(
            ProxmoxRefreshControl.__table__.update().values(
                enabled=True,
                runtime_reported_at=(NOW - timedelta(seconds=100)).replace(tzinfo=None),
                runtime_report_version=1,
                runtime_capability_enabled=True,
                runtime_report=old,
            )
        )
        session.commit()
        idle = {**FIELDS, "mode": "IDLE", "attempted": 0, "succeeded": 0}
        assert r.write_report(
            session, r.RuntimeObservation(sample_at=NOW - timedelta(seconds=2)), True, idle
        )
        first = session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one()
        assert first["runtime_report"]["last_background_success_at"] == r.iso(previous_success)
        assert first["runtime_report"]["last_background_failure_at"] == r.iso(previous_failure)
        assert r.project_status(first, NOW)["reason_code"] == "REFRESH_FAILED"
        confirmed = NOW - timedelta(seconds=1)
        assert r.write_report(
            session,
            r.RuntimeObservation(sample_at=confirmed, committed_success_at=confirmed),
            True,
            idle,
        )
        recovered = session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one()
        assert recovered["runtime_report"]["last_background_failure_at"] == r.iso(previous_failure)
        assert r.project_status(recovered, NOW)["reason_code"] == "WAITING_SCHEDULE"
        assert r.write_report(
            session,
            r.RuntimeObservation(sample_at=NOW, committed_success_at=previous_success),
            True,
            dict(FIELDS),
        )
        final = session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one()
        assert final["runtime_report"]["last_background_success_at"] == r.iso(confirmed)
        assert final["runtime_report"]["last_background_failure_at"] == r.iso(previous_failure)
        assert r.project_status(final, NOW)["state"] == "RUNNING"
