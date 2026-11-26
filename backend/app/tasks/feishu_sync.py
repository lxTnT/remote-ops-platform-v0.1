"""Hourly scheduler entry point for the Feishu hospital cache sync.

Deployment may invoke ``python -m app.tasks.feishu_sync`` from a cron/systemd
timer/container.  Scheduling itself stays outside the application process.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import overload

from app.core.config import get_settings
from app.db.session import SessionLocal, engine
from app.sync.provider import HttpFeishuBaseProvider
from app.sync.service import (
    FeishuHospitalSyncService,
    SyncAlreadyRunning,
    SyncResult,
    SyncSourceUnavailable,
)

logger = logging.getLogger(__name__)


@overload
def _run_feishu_sync(*, trigger: str, stop_requested: None = None) -> str: ...


@overload
def _run_feishu_sync(*, trigger: str, stop_requested: Callable[[], bool]) -> str | None: ...


def _run_feishu_sync(
    *, trigger: str, stop_requested: Callable[[], bool] | None = None
) -> str | None:
    """Run one non-overlapping sync and return its persisted run ID."""

    with engine.connect() as connection, SessionLocal(bind=connection) as session:
        service = FeishuHospitalSyncService(
            session, HttpFeishuBaseProvider(get_settings()), settings=get_settings()
        )
        result: SyncResult | None
        if stop_requested is None:
            result = service.sync(trigger=trigger)
        else:
            result = service.sync(trigger=trigger, stop_requested=stop_requested)
        if result is None:
            return None
        logger.info(
            "feishu hospital sync completed trigger=%s status=%s", trigger, result.status.value
        )
        return result.run_id


def run_scheduled_feishu_sync(*, stop_requested: Callable[[], bool] | None = None) -> str | None:
    """Run one scheduled sync without changing the persistent trigger contract."""

    if stop_requested is None:
        return _run_feishu_sync(trigger="scheduled")
    return _run_feishu_sync(trigger="scheduled", stop_requested=stop_requested)


def poll_feishu_schedule(*, stop_requested: Callable[[], bool]) -> None:
    settings = get_settings()
    with engine.connect() as connection, SessionLocal(bind=connection) as session:
        service = FeishuHospitalSyncService(
            session, HttpFeishuBaseProvider(settings), settings=settings
        )
        try:
            service.run_due(stop_requested)
        except SyncAlreadyRunning:
            # A controlled one-shot or another worker owns the batch.
            # The pending request and due time remain in the database.
            return


def run_controlled_manual_feishu_sync() -> str:
    """Run the explicit company-side one-shot sync and return its exact run ID."""

    return _run_feishu_sync(trigger="controlled_manual")


def main() -> int:
    try:
        run_id = run_controlled_manual_feishu_sync()
    except SyncAlreadyRunning:
        print("RESULT: FAIL")
        print("REASON: SYNC_ALREADY_RUNNING")
        return 1
    except SyncSourceUnavailable as exc:
        print("RESULT: FAIL")
        print(f"SYNC_RUN_ID: {exc.run_id}")
        print("REASON: SYNC_SOURCE_UNAVAILABLE")
        return 2
    print("SYNC_RUN_ID: " + run_id)
    print("RESULT: PASS")
    print("ACTION: controlled-manual-feishu-sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
