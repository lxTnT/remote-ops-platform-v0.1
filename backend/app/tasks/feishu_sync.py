"""Hourly scheduler entry point for the Feishu hospital cache sync.

Deployment may invoke ``python -m app.tasks.feishu_sync`` from a cron/systemd
timer/container.  Scheduling itself stays outside the application process.
"""

from __future__ import annotations

import logging

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.sync.provider import HttpFeishuBaseProvider
from app.sync.service import FeishuHospitalSyncService, SyncAlreadyRunning, SyncSourceUnavailable

logger = logging.getLogger(__name__)


def _run_feishu_sync(*, trigger: str) -> str:
    """Run one non-overlapping sync and return its persisted run ID."""

    with SessionLocal() as session:
        service = FeishuHospitalSyncService(
            session, HttpFeishuBaseProvider(get_settings()), settings=get_settings()
        )
        result = service.sync(trigger=trigger)
        logger.info(
            "feishu hospital sync completed trigger=%s status=%s", trigger, result.status.value
        )
        return result.run_id


def run_scheduled_feishu_sync() -> str:
    """Run one scheduled sync without changing the persistent trigger contract."""

    return _run_feishu_sync(trigger="scheduled")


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
