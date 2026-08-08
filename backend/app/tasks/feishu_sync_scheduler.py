"""Long-running hourly scheduler for the controlled application runtime."""

from __future__ import annotations

import logging
import time

from app.core.config import get_settings
from app.tasks.feishu_sync import run_scheduled_feishu_sync

logger = logging.getLogger(__name__)


def main() -> int:
    settings = get_settings()
    interval = getattr(settings, "feishu_sync_interval_seconds", 3600)
    while True:
        # The first interval is deliberately quiet.  It gives the controlled
        # deployment command a deterministic window to recreate this exact
        # container after .env changes and execute one controlled_manual run
        # inside it.  Database locking still rejects any real overlap.
        time.sleep(interval)
        try:
            run_scheduled_feishu_sync()
        except Exception:  # noqa: BLE001 - scheduler must survive one failed run.
            logger.exception("scheduled Feishu sync failed; retaining last successful cache")


if __name__ == "__main__":
    raise SystemExit(main())
