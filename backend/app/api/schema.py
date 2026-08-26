from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, field_serializer


def _utc_rfc3339(value: datetime) -> str:
    """Serialize API datetimes as explicit UTC RFC3339 values."""

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


class ApiModel(BaseModel):
    """Base model for public API request and response contracts."""

    @field_serializer("*", when_used="json", check_fields=False)
    def _serialize_api_value(self, value: Any) -> Any:
        return _utc_rfc3339(value) if isinstance(value, datetime) else value


class ApiFreshness(ApiModel):
    """Server-side timestamps accompanying a refreshable read model."""

    server_time: datetime
    data_updated_at: datetime | None
    last_successful_refresh_at: datetime


def api_freshness(*timestamps: datetime | None, now: datetime | None = None) -> ApiFreshness:
    """Build one explicit-UTC freshness contract for a successful read."""

    refreshed_at = now or datetime.now(timezone.utc)
    known_timestamps = [timestamp for timestamp in timestamps if timestamp is not None]
    return ApiFreshness(
        server_time=refreshed_at,
        data_updated_at=max(known_timestamps) if known_timestamps else None,
        last_successful_refresh_at=refreshed_at,
    )
