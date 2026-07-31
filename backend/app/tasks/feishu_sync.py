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


def run_scheduled_feishu_sync() -> str:
    """Run one non-overlapping scheduled sync and return its run ID."""

    with SessionLocal() as session:
        service = FeishuHospitalSyncService(
            session, HttpFeishuBaseProvider(get_settings()), settings=get_settings()
        )
        result = service.sync(trigger="scheduled")
        logger.info("feishu hospital sync completed status=%s", result.status.value)
        return result.run_id


def main() -> int:
    try:
        run_scheduled_feishu_sync()
    except SyncAlreadyRunning:
        logger.info("feishu hospital sync skipped because another run is active")
        return 0
    except SyncSourceUnavailable:
        logger.error("feishu hospital sync source unavailable")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
