from datetime import timedelta
from uuid import uuid4

import pytest

from app.errors import GatewayError
from app.models import EventRow
from app.service import EventWorker
from app.sql_store import SqlAlchemyStore
from app.store import EventState, MemoryStore, utcnow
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
