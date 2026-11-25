import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.errors import GatewayError
from app.models import EventRow
from app.service import EventWorker
from app.sql_store import SqlAlchemyStore
from app.store import DISCONNECT_REVOKE_PENDING, EventState, MemoryStore, utcnow
from tests.test_fe01221_business_mysql import _dead_letter_predecessor, _issued_mysql_service


@pytest.fixture(params=["memory", "sqlite"])
def event_context(request, tmp_path):
    url = f"sqlite:///{(tmp_path / 'events.db').as_posix()}"
    store = MemoryStore() if request.param == "memory" else SqlAlchemyStore(url)
    if isinstance(store, SqlAlchemyStore):
        store.initialize_schema()
    service, lease_id, launch, redirect = _issued_mysql_service(store, url)
    yield service, store, lease_id, launch, redirect
    if isinstance(store, SqlAlchemyStore):
        store.engine.dispose()


@pytest.mark.parametrize("fault", [None, "code", "hash", "digest", "lease"])
def test_explicit_dead_letter_requires_complete_matching_identity(event_context, fault):
    service, store, lease_id, launch, redirect = event_context
    connect, disconnect = _dead_letter_predecessor(store, service, lease_id, launch, redirect)
    if fault:
        changes = {
            "code": {"last_error_code": "CONTROL_API_UNAVAILABLE"},
            "hash": {"body_sha256": "0" * 64},
            "digest": {"ticket_digest": "0" * 64},
            "lease": {"lease_id": uuid4()},
        }[fault]
        if isinstance(store, SqlAlchemyStore):
            with store.sessions() as session:
                row = session.get(EventRow, connect.event_id)
                for key, value in changes.items():
                    setattr(row, key, value)
                session.commit()
        else:
            row = store.find_event(connect.event_key)
            for key, value in changes.items():
                setattr(row, key, value)
    claimed = store.claim_event(owner="disconnect-owner", now=utcnow(), lease_seconds=10)
    if fault:
        assert claimed is None
    else:
        assert claimed.event_id == disconnect.event_id
        assert claimed.predecessor_key == connect.event_key
        assert claimed.status == EventState.IN_FLIGHT
        assert store.find_event(connect.event_key).status == EventState.DEAD_LETTER


class UnknownControl:
    def send_event(self, **kwargs):
        raise GatewayError("EVENT_STATE_UNKNOWN", "synthetic unknown", 503)


class SequenceControl:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def send_event(self, **kwargs):
        self.calls.append(dict(kwargs))
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, Exception):
            raise outcome


@pytest.fixture
def queued_disconnect(event_context):
    service, store, _, _, redirect = event_context
    ticket = {
        "raw_ticket": redirect.ticket,
        "browser_session": redirect.browser_session,
        "guacamole_session_id": "release-fence-test-tunnel",
    }
    connect = service.extension_event(event_type="connect", **ticket)
    disconnect = service.extension_event(
        event_type="disconnect", disconnect_reason="server", **ticket
    )
    assert disconnect.body["canonicalization_version"] == "v1"
    worker = EventWorker(service.settings, store, SequenceControl([None]))
    assert worker.run_once().event_id == connect.event_id
    assert store.find_event(connect.event_key).status == EventState.DELIVERED
    return service, store, disconnect


def test_release_fence_disconnect_is_retried_with_original_authenticated_json(queued_disconnect):
    service, store, event = queued_disconnect
    settings = service.settings.model_copy(update={"backoff_seconds": [1]})
    control = SequenceControl([
        GatewayError(DISCONNECT_REVOKE_PENDING, "current revoke pending", 409), None,
    ])
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    now = utcnow()
    EventWorker(settings, store, control).run_once(now=now)
    deferred = store.find_event(event.event_key)
    assert deferred.status == EventState.RETRYABLE
    assert deferred.last_error_code == DISCONNECT_REVOKE_PENDING
    assert deferred.last_error_http_status == 409
    EventWorker(settings, store, control).run_once(now=now + timedelta(seconds=2))
    delivered = store.find_event(event.event_key)
    assert delivered.status == EventState.DELIVERED
    assert delivered.attempts == 2
    assert (
        delivered.event_id, delivered.body, delivered.body_sha256, delivered.predecessor_key
    ) == original
    expected = {
        "event_type": "disconnect", "payload": {**original[1], "payload_sha256": original[2]},
    }
    assert control.calls == [expected, expected]


@pytest.mark.parametrize("exhausted_by", ["attempts", "deadline", "lost_owner"])
def test_deferred_disconnect_budget_holds_exact_fact_without_resending(
    queued_disconnect, exhausted_by,
):
    service, store, event = queued_disconnect
    deadline = 5 if exhausted_by == "deadline" else 3600
    delay = 8 if exhausted_by == "deadline" else 1
    settings = service.settings.model_copy(update={
        "backoff_seconds": [delay],
        "event_retry_deadline_seconds": deadline,
        "max_event_attempts": 2,
    })
    control = SequenceControl([
        GatewayError(DISCONNECT_REVOKE_PENDING, "current revoke pending", 409),
        GatewayError("CONTROL_API_UNAVAILABLE", "synthetic transient", 503),
    ])
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    now = utcnow()
    EventWorker(settings, store, control).run_once(now=now)
    if exhausted_by == "lost_owner":
        claimed = store.claim_event(owner="lost-worker", now=now + timedelta(seconds=2),
                                    lease_seconds=1, deadline_seconds=deadline, max_attempts=2)
        assert claimed is not None and claimed.attempts == 2
        wakeup = now + timedelta(seconds=4)
    else:
        wakeup = now + timedelta(seconds=6 if exhausted_by == "deadline" else 2)
    EventWorker(settings, store, control).run_once(now=wakeup)
    held = store.find_event(event.event_key)
    assert held.status == EventState.MANUAL_HOLD
    assert held.last_error_class == "MANUAL_REVIEW_REQUIRED"
    assert (held.last_error_code, held.last_error_http_status) == (DISCONNECT_REVOKE_PENDING, 409)
    assert held.lease_owner is None and held.lease_expires_at is None
    assert len(control.calls) == (2 if exhausted_by == "attempts" else 1)
    assert (held.event_id, held.body, held.body_sha256, held.predecessor_key) == original
    if isinstance(store, SqlAlchemyStore):
        with store.sessions() as session:
            row = session.get(EventRow, original[0])
            assert (json.loads(row.body), row.body_sha256, row.status) == (
                original[1], original[2], "MANUAL_HOLD",
            )


def test_ordinary_disconnect_conflict_stays_nonretryable(queued_disconnect):
    service, store, event = queued_disconnect
    worker = EventWorker(service.settings, store, SequenceControl([
        GatewayError("EVENT_PAYLOAD_CONFLICT", "synthetic conflict", 409),
    ]))
    worker.run_once()
    retained = store.find_event(event.event_key)
    assert retained.status == EventState.DEAD_LETTER
    assert retained.last_error_code == "EVENT_PAYLOAD_CONFLICT"


def _capture_claimed_event(monkeypatch, store, event_key):
    snapshots = []
    claim_event = store.claim_event

    def capture(*args, **kwargs):
        claimed = claim_event(*args, **kwargs)
        if claimed is not None and claimed.event_key == event_key:
            snapshots.append(
                (
                    claimed.last_error_class,
                    claimed.last_error_code,
                    claimed.last_error_http_status,
                    claimed.attempts,
                    claimed.event_id,
                    dict(claimed.body),
                    claimed.body_sha256,
                    claimed.predecessor_key,
                )
            )
        return claimed

    monkeypatch.setattr(store, "claim_event", capture)
    return snapshots


class StoreObservingControl:
    def __init__(self, store, event_key):
        self.store = store
        self.event_key = event_key
        self.calls = []
        self.marker_at_send = []

    def send_event(self, **kwargs):
        self.calls.append(dict(kwargs))
        persisted = self.store.find_event(self.event_key)
        self.marker_at_send.append(
            (
                persisted.last_error_class,
                persisted.last_error_code,
                persisted.last_error_http_status,
                persisted.attempts,
            )
        )


def test_unknown_retry_then_hold_preserves_event_identity(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="unknown-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(update={"max_event_attempts": 2})
    worker = EventWorker(settings, store, UnknownControl())
    now = utcnow()
    worker.run_once(now=now)
    first = store.find_event(event.event_key)
    assert first.status == EventState.RETRYABLE
    worker.run_once(now=now + timedelta(seconds=max(settings.backoff_seconds) + 1))
    held = store.find_event(event.event_key)
    assert held.status == EventState.MANUAL_HOLD
    assert held.last_error_class == "MANUAL_REVIEW_REQUIRED"
    assert held.last_error_code == "EVENT_STATE_UNKNOWN"
    assert held.last_error_http_status == 503
    assert held.lease_owner is None and held.lease_expires_at is None
    assert held.attempts == 2
    assert (held.event_id, held.body, held.body_sha256, held.predecessor_key) == original
    assert store.claim_event(owner="third", now=now + timedelta(days=1), lease_seconds=10) is None


def test_stale_owner_cannot_hold_new_owner_delivery(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="owner-tunnel",
    )
    now = utcnow()
    assert store.claim_event(owner="old", now=now, lease_seconds=1).event_id == event.event_id
    assert (
        store.claim_event(owner="new", now=now + timedelta(seconds=2), lease_seconds=10).event_id
        == event.event_id
    )
    store.mark_delivered(event.event_id, owner="new", now=now + timedelta(seconds=3))
    assert not store.mark_manual_hold(
        event.event_id,
        owner="old",
        error_code="COMMIT_RESULT_UNKNOWN",
        error_http_status=503,
        now=now,
    )
    assert store.find_event(event.event_key).status == EventState.DELIVERED


def test_worker_does_not_send_unknown_retry_after_deadline(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="deadline-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 5,
            "max_event_attempts": 3,
            "backoff_seconds": [8],
        }
    )
    control = SequenceControl(
        [
            GatewayError("EVENT_STATE_UNKNOWN", "synthetic unknown", 503),
            GatewayError("EVENT_STATE_UNKNOWN", "synthetic unknown", 503),
        ]
    )
    worker = EventWorker(settings, store, control)
    started = utcnow()
    worker.run_once(now=started)
    first = store.find_event(event.event_key)
    assert first.status == EventState.RETRYABLE
    assert first.last_error_class == "EVENT_STATE_UNKNOWN"
    assert first.next_attempt_at > started + timedelta(seconds=5)

    retry_time_after_deadline = started + timedelta(seconds=6)
    assert retry_time_after_deadline < first.next_attempt_at
    worker.run_once(now=retry_time_after_deadline)
    observed = store.find_event(event.event_key)
    observed_contract = (
        len(control.calls),
        observed.status,
        observed.attempts,
        observed.lease_owner,
        observed.lease_expires_at,
        observed.event_id,
        observed.body,
        observed.body_sha256,
        observed.predecessor_key,
    )
    assert observed_contract == (
        1,
        EventState.MANUAL_HOLD,
        1,
        None,
        None,
        *original,
    ), f"observed={observed_contract!r}"


def test_expired_owner_recovery_does_not_exceed_persisted_unknown_budget(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="expired-owner-budget-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 3600,
            "max_event_attempts": 2,
            "backoff_seconds": [1],
        }
    )
    control = SequenceControl(
        [GatewayError("EVENT_STATE_UNKNOWN", "synthetic unknown", 503), None]
    )
    now = utcnow()
    first_worker = EventWorker(settings, store, control)
    first_worker.run_once(now=now)
    retry = store.find_event(event.event_key)
    assert retry.status == EventState.RETRYABLE
    assert retry.last_error_class == "EVENT_STATE_UNKNOWN"
    assert retry.attempts == 1

    # Persist the second, budget-exhausting claim as IN_FLIGHT to model a worker
    # that exited before storing its delivery outcome. The prior UNKNOWN remains
    # durable and explicit; this is not a synthetic ordinary transport error.
    claim_time = now + timedelta(seconds=3)
    stale = store.claim_event(
        owner="expired-owner-fixture",
        now=claim_time,
        lease_seconds=1,
        deadline_seconds=3600,
        max_attempts=settings.max_event_attempts,
    )
    assert stale is not None and stale.status == EventState.IN_FLIGHT
    assert stale.attempts == settings.max_event_attempts
    persisted = store.find_event(event.event_key)
    assert persisted.last_error_class == "EVENT_STATE_UNKNOWN"
    assert persisted.lease_owner == "expired-owner-fixture"

    recovery_worker = EventWorker(settings, store, control)
    recovery_worker.run_once(now=claim_time + timedelta(seconds=2))
    recovered = store.find_event(event.event_key)
    recovered_contract = (
        len(control.calls),
        recovered.status,
        recovered.attempts,
        recovered.lease_owner,
        recovered.lease_expires_at,
        recovered.event_id,
        recovered.body,
        recovered.body_sha256,
        recovered.predecessor_key,
    )
    assert recovered_contract == (
        1,
        EventState.MANUAL_HOLD,
        settings.max_event_attempts,
        None,
        None,
        *original,
    ), f"recovered={recovered_contract!r}"


def test_normal_unknown_retry_reuses_same_event_within_budget(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="within-budget-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 3600,
            "max_event_attempts": 2,
            "backoff_seconds": [1],
        }
    )
    control = SequenceControl(
        [GatewayError("EVENT_STATE_UNKNOWN", "synthetic unknown", 503), None]
    )
    worker = EventWorker(settings, store, control)
    now = utcnow()
    worker.run_once(now=now)
    worker.run_once(now=now + timedelta(seconds=2))
    delivered = store.find_event(event.event_key)
    assert len(control.calls) == 2
    assert all(call["payload"]["event_id"] == str(original[0]) for call in control.calls)
    assert delivered.status == EventState.DELIVERED
    assert delivered.attempts == 2
    assert (
        delivered.event_id,
        delivered.body,
        delivered.body_sha256,
        delivered.predecessor_key,
    ) == (
        *original,
    )


def test_unexpired_event_owner_cannot_be_stolen(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="active-owner-tunnel",
    )
    now = utcnow()
    first = store.claim_event(owner="active-owner", now=now, lease_seconds=10)
    assert first is not None and first.event_id == event.event_id
    competing = store.claim_event(
        owner="competing-owner", now=now + timedelta(seconds=9), lease_seconds=10
    )
    assert competing is None
    held = store.find_event(event.event_key)
    assert held.status == EventState.IN_FLIGHT
    assert held.lease_owner == "active-owner"
    assert held.attempts == 1


def test_expired_owner_without_unknown_code_holds_without_another_send(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="expired-owner-no-code-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(
        update={"event_retry_deadline_seconds": 3600, "max_event_attempts": 1}
    )
    now = utcnow()
    stale = store.claim_event(
        owner="crashed-owner",
        now=now,
        lease_seconds=1,
        deadline_seconds=settings.event_retry_deadline_seconds,
        max_attempts=settings.max_event_attempts,
    )
    assert stale is not None and stale.status == EventState.IN_FLIGHT
    assert stale.attempts == settings.max_event_attempts

    control = SequenceControl([])
    worker = EventWorker(settings, store, control)
    worker.run_once(now=now + timedelta(seconds=2))
    held = store.find_event(event.event_key)
    assert held.status == EventState.MANUAL_HOLD
    assert held.last_error_class == "MANUAL_REVIEW_REQUIRED"
    assert held.last_error_code == "COMMIT_RESULT_UNKNOWN"
    assert held.last_error_http_status is None
    assert held.attempts == settings.max_event_attempts
    assert held.lease_owner is None and held.lease_expires_at is None
    assert (held.event_id, held.body, held.body_sha256, held.predecessor_key) == original
    assert control.calls == []
    assert store.claim_event(
        owner="later-owner", now=now + timedelta(days=1), lease_seconds=10
    ) is None


def test_expired_unknown_owner_recovery_rechecks_deadline_before_send(
    event_context, monkeypatch
):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="recovered-unknown-deadline-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 5,
            "max_event_attempts": 3,
            "backoff_seconds": [1],
        }
    )
    created_at = event.created_at
    stale = store.claim_event(
        owner="crashed-owner",
        now=created_at,
        lease_seconds=1,
        deadline_seconds=settings.event_retry_deadline_seconds,
        max_attempts=settings.max_event_attempts,
    )
    assert stale is not None and stale.status == EventState.IN_FLIGHT
    assert stale.attempts == 1
    assert stale.last_error_class is None and stale.last_error_code is None

    claim_snapshot = _capture_claimed_event(monkeypatch, store, event.event_key)
    control = SequenceControl([None])
    worker = EventWorker(settings, store, control)
    claim_time = created_at + timedelta(seconds=2)
    deadline = created_at + timedelta(seconds=5)
    clock_values = iter([claim_time, deadline])
    monkeypatch.setattr("app.service.utcnow", lambda: next(clock_values, deadline))
    worker.run_once()

    held = store.find_event(event.event_key)
    observed_marker = claim_snapshot[0][:3] if claim_snapshot else None
    assert not control.calls, (
        f"control_calls={len(control.calls)}, claimed_marker={observed_marker}, "
        f"final_status={held.status.value}, attempts={held.attempts}"
    )
    assert claim_snapshot == [
        (
            "COMMIT_RESULT_UNKNOWN",
            "COMMIT_RESULT_UNKNOWN",
            None,
            2,
            *original,
        )
    ]
    assert held.status == EventState.MANUAL_HOLD
    assert held.last_error_class == "MANUAL_REVIEW_REQUIRED"
    assert held.last_error_code == "COMMIT_RESULT_UNKNOWN"
    assert held.last_error_http_status is None
    assert held.attempts == 2
    assert held.lease_owner is None and held.lease_expires_at is None
    assert (held.event_id, held.body, held.body_sha256, held.predecessor_key) == original


def test_expired_unknown_owner_recovery_allows_last_attempt_before_deadline(
    event_context, monkeypatch
):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="recovered-unknown-last-attempt-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 30,
            "max_event_attempts": 2,
            "backoff_seconds": [1],
        }
    )
    created_at = event.created_at
    stale = store.claim_event(
        owner="last-attempt-crashed-owner",
        now=created_at,
        lease_seconds=1,
        deadline_seconds=settings.event_retry_deadline_seconds,
        max_attempts=settings.max_event_attempts,
    )
    assert stale is not None and stale.status == EventState.IN_FLIGHT
    assert stale.attempts == 1

    claim_snapshot = _capture_claimed_event(monkeypatch, store, event.event_key)
    control = StoreObservingControl(store, event.event_key)
    worker = EventWorker(settings, store, control)
    worker.run_once(now=created_at + timedelta(seconds=2))

    delivered = store.find_event(event.event_key)
    expected_marker = ("COMMIT_RESULT_UNKNOWN", "COMMIT_RESULT_UNKNOWN", None, 2)
    assert claim_snapshot == [(*expected_marker, *original)]
    assert control.marker_at_send == [expected_marker]
    assert len(control.calls) == 1
    assert delivered.status == EventState.DELIVERED
    assert delivered.attempts == settings.max_event_attempts
    assert (
        delivered.event_id,
        delivered.body,
        delivered.body_sha256,
        delivered.predecessor_key,
    ) == original


def test_expired_unknown_owner_marker_survives_future_backoff_until_deadline(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="recovered-unknown-future-backoff-tunnel",
    )
    original = (event.event_id, dict(event.body), event.body_sha256, event.predecessor_key)
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 5,
            "max_event_attempts": 3,
            "backoff_seconds": [30],
        }
    )
    created_at = event.created_at
    stale = store.claim_event(
        owner="future-backoff-crashed-owner",
        now=created_at,
        lease_seconds=1,
        deadline_seconds=settings.event_retry_deadline_seconds,
        max_attempts=settings.max_event_attempts,
    )
    assert stale is not None and stale.status == EventState.IN_FLIGHT
    assert stale.attempts == 1
    future_retry = created_at + timedelta(seconds=30)
    if isinstance(store, SqlAlchemyStore):
        with store.sessions() as session:
            row = session.get(EventRow, event.event_id)
            assert row is not None
            row.next_attempt_at = future_retry
            session.commit()
    else:
        store.find_event(event.event_key).next_attempt_at = future_retry

    control = SequenceControl([None])
    worker = EventWorker(settings, store, control)
    claim_time = created_at + timedelta(seconds=2)
    worker.run_once(now=claim_time)
    recovered = store.find_event(event.event_key)
    assert control.calls == []
    assert recovered.status == EventState.RETRYABLE
    assert recovered.attempts == 1
    assert recovered.last_error_class == "COMMIT_RESULT_UNKNOWN"
    assert recovered.last_error_code == "COMMIT_RESULT_UNKNOWN"
    assert recovered.last_error_http_status is None
    assert recovered.lease_owner is None and recovered.lease_expires_at is None
    assert (
        recovered.event_id,
        recovered.body,
        recovered.body_sha256,
        recovered.predecessor_key,
    ) == original

    worker.run_once(now=created_at + timedelta(seconds=5))
    held = store.find_event(event.event_key)
    assert control.calls == []
    assert held.status == EventState.MANUAL_HOLD
    assert held.last_error_class == "MANUAL_REVIEW_REQUIRED"
    assert held.last_error_code == "COMMIT_RESULT_UNKNOWN"
    assert held.last_error_http_status is None
    assert held.attempts == 1
    assert held.lease_owner is None and held.lease_expires_at is None
    assert (held.event_id, held.body, held.body_sha256, held.predecessor_key) == original


def test_worker_holds_unknown_if_deadline_crosses_after_claim(event_context, monkeypatch):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="deadline-crossed-in-flight-tunnel",
    )
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 5,
            "max_event_attempts": 3,
            "backoff_seconds": [1],
        }
    )
    control = SequenceControl(
        [GatewayError("EVENT_STATE_UNKNOWN", "synthetic unknown", 503), None]
    )
    worker = EventWorker(settings, store, control)
    created_at = event.created_at
    worker.run_once(now=created_at)
    retry = store.find_event(event.event_key)
    assert retry.status == EventState.RETRYABLE
    assert retry.next_attempt_at < created_at + timedelta(seconds=4)

    clock_values = iter(
        [created_at + timedelta(seconds=4), created_at + timedelta(seconds=5)]
    )
    monkeypatch.setattr("app.service.utcnow", lambda: next(clock_values))
    worker.run_once()

    held = store.find_event(event.event_key)
    assert held.status == EventState.MANUAL_HOLD
    assert held.attempts == 2
    assert held.lease_owner is None and held.lease_expires_at is None
    assert len(control.calls) == 1


def test_control_api_unavailable_is_not_unknown_budget_evidence(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="ordinary-control-error-tunnel",
    )
    settings = service.settings.model_copy(
        update={
            "event_retry_deadline_seconds": 3600,
            "max_event_attempts": 2,
            "backoff_seconds": [30],
        }
    )
    control = SequenceControl(
        [GatewayError("CONTROL_API_UNAVAILABLE", "ordinary failure", 503)]
    )
    now = utcnow()
    EventWorker(settings, store, control).run_once(now=now)
    retry = store.find_event(event.event_key)
    assert retry.status == EventState.RETRYABLE
    assert retry.last_error_code == "CONTROL_API_UNAVAILABLE"

    if isinstance(store, SqlAlchemyStore):
        with store.sessions() as session:
            row = session.get(EventRow, event.event_id)
            assert row is not None
            row.attempts = settings.max_event_attempts
            session.commit()
    else:
        retry.attempts = settings.max_event_attempts

    claimed = store.claim_event(
        owner="ordinary-error-owner",
        now=now + timedelta(seconds=5),
        lease_seconds=10,
        deadline_seconds=settings.event_retry_deadline_seconds,
        max_attempts=settings.max_event_attempts,
    )
    assert claimed is None
    unchanged = store.find_event(event.event_key)
    assert unchanged.status == EventState.RETRYABLE
    assert unchanged.last_error_code == "CONTROL_API_UNAVAILABLE"


def test_stale_owner_cannot_overwrite_new_owner_or_manual_hold(event_context):
    service, store, _, _, redirect = event_context
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="owner-hold-tunnel",
    )
    now = utcnow()
    old = store.claim_event(owner="stale-owner", now=now, lease_seconds=1)
    assert old is not None
    fresh = store.claim_event(
        owner="fresh-owner", now=now + timedelta(seconds=2), lease_seconds=10
    )
    assert fresh is not None and fresh.event_id == event.event_id

    store.mark_delivered(event.event_id, now=now + timedelta(seconds=3), owner="stale-owner")
    store.mark_retryable(
        event.event_id,
        now=now + timedelta(seconds=3),
        next_attempt=now + timedelta(seconds=4),
        error_class="EVENT_STATE_UNKNOWN",
        owner="stale-owner",
    )
    assert not store.mark_manual_hold(
        event.event_id,
        error_code="COMMIT_RESULT_UNKNOWN",
        error_http_status=503,
        owner="stale-owner",
        now=now + timedelta(seconds=3),
    )
    active = store.find_event(event.event_key)
    assert active.status == EventState.IN_FLIGHT
    assert active.lease_owner == "fresh-owner"
    assert active.attempts == 2

    assert store.mark_manual_hold(
        event.event_id,
        error_code="EVENT_STATE_UNKNOWN",
        error_http_status=503,
        owner="fresh-owner",
        now=now + timedelta(seconds=4),
    )
    store.mark_delivered(event.event_id, now=now + timedelta(seconds=5), owner="stale-owner")
    store.mark_retryable(
        event.event_id,
        now=now + timedelta(seconds=5),
        next_attempt=now + timedelta(seconds=6),
        error_class="EVENT_STATE_UNKNOWN",
        owner="stale-owner",
    )
    held = store.find_event(event.event_key)
    assert held.status == EventState.MANUAL_HOLD
    assert held.lease_owner is None and held.lease_expires_at is None


def test_worker_does_not_send_when_sql_claim_commit_fails(event_context):
    service, store, _, _, redirect = event_context
    if not isinstance(store, SqlAlchemyStore):
        pytest.skip("claim commit failure requires the SQL-backed store")
    service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id="claim-commit-failure-tunnel",
    )
    def fail_commit(session: Session) -> None:
        if session.get_bind() is store.engine:
            raise RuntimeError("synthetic claim commit failure")

    control = SequenceControl([None])
    worker = EventWorker(service.settings, store, control)
    event.listen(Session, "before_commit", fail_commit)
    try:
        assert worker.run_once(now=utcnow()) is None
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert control.calls == []
