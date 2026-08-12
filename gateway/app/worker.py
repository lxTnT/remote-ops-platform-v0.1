"""Long-running Gateway event-outbox delivery worker."""

from __future__ import annotations

import logging
import time

from app.client import ControlClient
from app.config import get_settings
from app.service import EventWorker
from app.sql_store import SqlAlchemyStore
from app.store import utcnow

logger = logging.getLogger(__name__)


def main() -> None:
    settings = get_settings()
    store = SqlAlchemyStore(settings.database_url.get_secret_value())
    control = ControlClient(settings)
    worker = EventWorker(settings, store, control)
    last_reap = 0.0
    while True:
        try:
            now = time.monotonic()
            if now - last_reap >= settings.browser_session_reap_interval_seconds:
                reaped = store.reap_expired_unconnected_sessions(
                    now=utcnow(),
                    grace_seconds=settings.browser_session_reap_grace_seconds,
                )
                if reaped:
                    logger.info("GATEWAY_BROWSER_SESSION_REAP count=%s", reaped)
                last_reap = now
            worker.run_once()
        except Exception:
            # A malformed row or transient database/provider fault must not
            # terminate the supervisor-managed worker process.
            logger.exception("gateway event worker iteration failed")
        time.sleep(1)


if __name__ == "__main__":
    main()
