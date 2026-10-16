"""Durable file-transfer outbox delivery.

The extension reports protocol transitions to the API, which persists the
record, audit row, and outbox row in one transaction.  This worker provides a
bounded, retryable consumer for the outbox.  It deliberately has no network
or browser side effect: a future operational sink can be injected, while the
default consumer acknowledges the already-durable audit event exactly once.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import FileTransferOutbox, utcnow

READY = "READY"
IN_FLIGHT = "IN_FLIGHT"


class _ClaimStopped(Exception):
    """Abort only this worker's not-yet-durable claim transaction."""


DELIVERED = "DELIVERED"
RETRYABLE = "RETRYABLE"
DEAD_LETTER = "DEAD_LETTER"

logger = logging.getLogger(__name__)

TransferOutboxConsumer = Callable[[Mapping[str, object]], None]


def run_file_transfer_outbox_once(
    session: Session,
    *,
    settings: Settings | None = None,
    consumer: TransferOutboxConsumer | None = None,
    now: datetime | None = None,
    owner: str | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> FileTransferOutbox | None:
    """Claim and deliver one transfer outbox row.

    Claim and final state updates are separate transactions around the
    optional sink call. Expired claims are made retryable first, so a worker
    crash cannot strand an event indefinitely. A duplicate delivery is safe:
    the unique `(transfer_id,event_kind)` constraint and terminal record state
    are the durable idempotency boundary.
    """

    if stop_requested is not None and stop_requested():
        return None
    effective = settings or get_settings()
    current = now or utcnow()
    worker_owner = owner or str(uuid4())
    row: FileTransferOutbox | None = None
    try:
        with session.begin():
            session.execute(
                update(FileTransferOutbox)
                .where(
                    FileTransferOutbox.status == IN_FLIGHT,
                    FileTransferOutbox.lease_expires_at <= current,
                )
                .values(status=RETRYABLE, lease_owner=None, lease_expires_at=None)
            )
            row = session.scalar(
                select(FileTransferOutbox)
                .where(
                    FileTransferOutbox.status.in_((READY, RETRYABLE)),
                    FileTransferOutbox.next_attempt_at <= current,
                )
                .order_by(FileTransferOutbox.next_attempt_at, FileTransferOutbox.id)
                .with_for_update(skip_locked=True)
            )
            if row is not None:
                if stop_requested is not None and stop_requested():
                    raise _ClaimStopped()
                row.status = IN_FLIGHT
                row.lease_owner = worker_owner
                row.lease_expires_at = current + timedelta(
                    seconds=effective.file_transfer_outbox_lease_seconds
                )
                row.attempts += 1
                event_id = row.id
                payload = dict(row.payload)
                attempt = row.attempts
            if stop_requested is not None:
                session.flush()
                if stop_requested():
                    raise _ClaimStopped()
    except _ClaimStopped:
        return None

    if row is None:
        return None

    try:
        if consumer is not None:
            consumer(payload)
    except Exception as exc:
        result_status = RETRYABLE
        with session.begin():
            persisted = session.scalar(
                select(FileTransferOutbox).where(
                    FileTransferOutbox.id == event_id,
                    FileTransferOutbox.status == IN_FLIGHT,
                    FileTransferOutbox.lease_owner == worker_owner,
                )
            )
            if persisted is not None:
                persisted.lease_owner = None
                persisted.lease_expires_at = None
                persisted.last_error_code = "TRANSFER_OUTBOX_DELIVERY_FAILED"
                if persisted.attempts >= effective.file_transfer_outbox_max_attempts:
                    persisted.status = DEAD_LETTER
                    result_status = DEAD_LETTER
                else:
                    persisted.status = RETRYABLE
                    persisted.next_attempt_at = current + timedelta(
                        seconds=effective.file_transfer_outbox_retry_seconds
                    )
        logger.error(
            "FILE_TRANSFER_OUTBOX_DEFERRED attempt=%s exception_type=%s",
            attempt,
            type(exc).__name__,
        )
        # Keep the result available to a bounded drain even when SQLAlchemy
        # expires mapped attributes after the claim transaction commits.
        row.__dict__["_last_delivery_status"] = result_status
        return row

    with session.begin():
        persisted = session.scalar(
            select(FileTransferOutbox).where(
                FileTransferOutbox.id == event_id,
                FileTransferOutbox.status == IN_FLIGHT,
                FileTransferOutbox.lease_owner == worker_owner,
            )
        )
        if persisted is not None:
            persisted.status = DELIVERED
            persisted.delivered_at = current
            persisted.lease_owner = None
            persisted.lease_expires_at = None
            persisted.last_error_code = None
    row.__dict__["_last_delivery_status"] = DELIVERED
    logger.info("FILE_TRANSFER_OUTBOX_DELIVERED attempt=%s", attempt)
    return row


def drain_file_transfer_outbox(
    session: Session,
    *,
    settings: Settings | None = None,
    consumer: TransferOutboxConsumer | None = None,
    limit: int = 100,
    now: datetime | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> int:
    """Deliver at most `limit` rows in one bounded worker pass."""

    if limit < 1:
        raise ValueError("outbox drain limit must be positive")
    delivered = 0
    for _ in range(limit):
        if stop_requested is not None and stop_requested():
            break
        if stop_requested is None:
            row = run_file_transfer_outbox_once(
                session, settings=settings, consumer=consumer, now=now,
            )
        else:
            row = run_file_transfer_outbox_once(
                session, settings=settings, consumer=consumer, now=now,
                stop_requested=stop_requested,
            )
        if row is None:
            break
        # A failed delivery is left retryable/dead-letter. Do not spin on the
        # same row in one pass.
        if row.__dict__.get("_last_delivery_status") == DELIVERED:
            delivered += 1
    return delivered


__all__ = [
    "DEAD_LETTER",
    "DELIVERED",
    "IN_FLIGHT",
    "READY",
    "RETRYABLE",
    "drain_file_transfer_outbox",
    "run_file_transfer_outbox_once",
]
