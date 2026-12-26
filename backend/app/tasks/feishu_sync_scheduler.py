"""Poll the durable Feishu synchronization schedule from the credential-owning worker."""

from __future__ import annotations

import logging
import signal
import threading

from app.tasks.feishu_sync import poll_feishu_schedule

logger = logging.getLogger(__name__)
POLL_SECONDS = 5


def main() -> int:
    stopping = threading.Event()
    previous = {
        sig: signal.signal(sig, lambda *_: stopping.set())
        for sig in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        while not stopping.wait(POLL_SECONDS):
            try:
                poll_feishu_schedule(stop_requested=stopping.is_set)
            except Exception:  # noqa: BLE001 - scheduler must survive one failed run.
                logger.error("scheduled Feishu sync failed; retaining last successful cache")
                if stopping.is_set():
                    return 1
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        logger.error("Feishu scheduler stopped unexpectedly")
        raise SystemExit(1) from None
