import json
import logging
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit


class RedactQueryFilter(logging.Filter):
    """Remove OAuth query parameters from access-log record arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._redact(value) for value in record.args)
        return True

    @staticmethod
    def _redact(value: object) -> object:
        if not isinstance(value, str) or "?" not in value:
            return value
        parsed = urlsplit(value)
        if parsed.query:
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        if value.startswith("/"):
            return value.split("?", 1)[0]
        return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactQueryFilter())
    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)
    # The stdlib provider does not use httpx; suppress its client access lines
    # so tests and local tooling cannot echo OAuth query parameters.
    logging.getLogger("httpx").setLevel(logging.WARNING)
