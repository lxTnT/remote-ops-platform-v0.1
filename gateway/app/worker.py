"""Long-running Gateway event-outbox delivery worker."""

from __future__ import annotations

import logging
import time

from app.client import ControlClient
from app.config import get_settings
from app.service import EventWorker
from app.sql_store import SqlAlchemyStore

logger = logging.getLogger(__name__)


def main() -> None:
    settings = get_settings()
    store = SqlAlchemyStore(settings.database_url.get_secret_value())
    control = ControlClient(settings)
    worker = EventWorker(settings, store, control)
    while True:
        try:
            worker.run_once()
        except Exception:
            # A malformed row or transient database/provider fault must not
            # terminate the supervisor-managed worker process.
            logger.exception("gateway event worker iteration failed")
        time.sleep(1)


if __name__ == "__main__":
    main()
