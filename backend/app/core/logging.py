import json
import logging
import re
from datetime import datetime, timezone


_PRIVATE = re.compile(
    r"(?i)(?:https?://|/api/|/guacamole/|/v1/browser/|[?][^ ]*=|"
    r"\b(?:bearer|basic)\s+|(?:cookie|authorization|password|token|secret)[\"']?\s*[:=])"
)


class RedactQueryFilter(logging.Filter):
    """Reject a whole unsafe message, including trailing parameters and context."""

    def filter(self, record: logging.LogRecord) -> bool:
        if _PRIVATE.search(record.getMessage()):
            record.msg, record.args = "Sensitive diagnostic omitted", ()
        if record.exc_info:
            record.msg = f"Exception type={getattr(record.exc_info[0], '__name__', 'unknown')}"
            record.args, record.exc_info = (), None
        record.exc_text = record.stack_info = None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactQueryFilter())
    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)
    # The stdlib provider does not use httpx; suppress its client access lines
    # so tests and local tooling cannot echo OAuth query parameters.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Uvicorn uses a non-propagating logger; its default traceback otherwise
    # renders the same exception again with SQL parameters and request data.
    server = logging.getLogger("uvicorn.error")
    if not any(isinstance(item, RedactQueryFilter) for item in server.filters):
        server.addFilter(RedactQueryFilter())
