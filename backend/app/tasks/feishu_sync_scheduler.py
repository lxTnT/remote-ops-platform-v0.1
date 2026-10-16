"""Long-running hourly scheduler for the controlled application runtime."""

from __future__ import annotations

import logging
import signal
import threading

from app.core.config import get_settings
from app.tasks.feishu_sync import run_scheduled_feishu_sync

logger = logging.getLogger(__name__)


def main() -> int:
    settings = get_settings()
    interval = getattr(settings, "feishu_sync_interval_seconds", 3600)
    stopping = threading.Event()
    previous = {
        sig: signal.signal(sig, lambda *_: stopping.set())
        for sig in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        # The first interval is deliberately quiet.  It gives the controlled
        # deployment command a deterministic window to recreate this exact
        # container after .env changes and execute one controlled_manual run
        # inside it.  Database locking still rejects any real overlap.
        while not stopping.wait(interval):
            try:
                run_scheduled_feishu_sync(stop_requested=stopping.is_set)
            except Exception:  # noqa: BLE001 - scheduler must survive one failed run.
                logger.exception("scheduled Feishu sync failed; retaining last successful cache")
                if stopping.is_set():
                    raise
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main())
