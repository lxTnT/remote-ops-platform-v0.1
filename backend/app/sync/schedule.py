"""Durable scheduling state shared by administrators and the Feishu worker."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.db.models import FeishuSyncSchedule, SyncRun, SyncRunStatus


def locked_schedule(session: Session) -> FeishuSyncSchedule:
    # The singleton is created lazily so the deployment's original interval is
    # read from the actual worker rather than hard-coded by an offline migration.
    dialect = session.get_bind().dialect.name
    if dialect == "mysql":
        query = mysql_insert(FeishuSyncSchedule).values(id=1, revision=0)
        session.execute(query.on_duplicate_key_update(id=1))
    elif dialect == "sqlite":
        session.execute(
            sqlite_insert(FeishuSyncSchedule).values(id=1, revision=0).on_conflict_do_nothing()
        )
    else:
        raise RuntimeError("Unsupported synchronization database")
    return session.scalars(
        select(FeishuSyncSchedule)
        .where(FeishuSyncSchedule.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def effective_interval(schedule: FeishuSyncSchedule | None, fallback: int) -> int:
    if schedule is None:
        return fallback
    return schedule.interval_seconds or schedule.worker_default_seconds or fallback


def prepare_worker_run(
    schedule: FeishuSyncSchedule, default_seconds: int, now: datetime
) -> SyncRun | None:
    previous_default = schedule.worker_default_seconds
    schedule.worker_default_seconds = default_seconds
    interval = timedelta(seconds=effective_interval(schedule, default_seconds))
    if schedule.next_run_at is None or (
        schedule.interval_seconds is None and previous_default != default_seconds
    ):
        schedule.next_run_at = now + interval
    if schedule.pending_request_id is None and now < schedule.next_run_at:
        return None
    run = SyncRun(
        id=schedule.pending_request_id or uuid4(),
        provider="feishu_base",
        trigger="admin_request" if schedule.pending_request_id else "scheduled",
        status=SyncRunStatus.RUNNING,
        started_at=now,
    )
    schedule.last_run_id = run.id
    schedule.pending_request_id = None
    schedule.pending_requested_at = None
    schedule.pending_actor_id = None
    schedule.next_run_at = now + interval
    return run
