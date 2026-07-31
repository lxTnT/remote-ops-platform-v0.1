"""Database-specific types shared by the domain models."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import BINARY, BLOB, TypeDecorator
from sqlalchemy.dialects import mysql


class UUIDBinary(TypeDecorator[uuid.UUID]):
    """Store UUIDs as compact 16-byte values on every supported database."""

    impl = BINARY(16)
    cache_ok = True

    @property
    def python_type(self) -> type[uuid.UUID]:
        return uuid.UUID

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "mysql":
            return dialect.type_descriptor(mysql.BINARY(16))
        return dialect.type_descriptor(BLOB())

    def process_bind_param(self, value: uuid.UUID | str | None, dialect: Any) -> bytes | None:
        del dialect
        if value is None:
            return None
        if isinstance(value, str):
            value = uuid.UUID(value)
        if not isinstance(value, uuid.UUID):
            raise TypeError(f"Expected UUID or UUID string, got {type(value)!r}")
        return value.bytes

    def process_result_value(
        self, value: bytes | str | uuid.UUID | None, dialect: Any
    ) -> uuid.UUID | None:
        del dialect
        if value is None or isinstance(value, uuid.UUID):
            return value
        if isinstance(value, str):
            return uuid.UUID(value)
        return uuid.UUID(bytes=bytes(value))
