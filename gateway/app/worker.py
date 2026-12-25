"""Long-running Gateway event-outbox delivery worker."""

from __future__ import annotations

import logging
import time

from app.client import ControlClient
from app.collaboration import CollaborationCoordinator
from app.config import Settings, get_settings
from app.errors import GatewayError
from app.service import EventWorker
from app.sql_store import SqlAlchemyStore
from app.store import utcnow

logger = logging.getLogger(__name__)


def run_reaper_once(store: SqlAlchemyStore, settings: Settings) -> int:
    """Run one redacted browser-session cleanup pass and report its count."""

    reaped = store.reap_expired_unconnected_sessions(
        now=utcnow(),
        grace_seconds=settings.browser_session_reap_grace_seconds,
    )
    # Log zero as well as positive counts: absence of a count must not be
    # mistaken for a worker that never reached the scheduled scan.
    logger.info("GATEWAY_BROWSER_SESSION_REAP count=%s", reaped)
    return reaped


def main() -> None:
    settings = get_settings()
    store = SqlAlchemyStore(settings.database_url.get_secret_value())
    control = ControlClient(settings)
    worker = EventWorker(settings, store, control)
    collaboration = CollaborationCoordinator(settings, store, control)
    last_reap = 0.0
    while True:
        try:
            now = time.monotonic()
            if now - last_reap >= settings.browser_session_reap_interval_seconds:
                run_reaper_once(store, settings)
                last_reap = now
                try:
                    collaboration.replay_owner_timeout()
                except GatewayError:
                    logger.warning("COLLABORATION_OWNER_TIMEOUT_REPLAY_PENDING")
            worker.run_once()
        except Exception:
            # A malformed row or transient database/provider fault must not
            # terminate the supervisor-managed worker process.
            logger.error("gateway event worker iteration failed")
        time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logger.error("gateway worker stopped unexpectedly")
        raise SystemExit(1) from None
