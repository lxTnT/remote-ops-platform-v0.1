"""Exact read-only Backend control schema for the FE-014 A1 runtime."""

from sqlalchemy import text, types
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Connection
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.orm import Session

BACKEND_SCHEMA_REVISIONS = frozenset({"20261016_0025"})
_CONTROL_COLUMNS = {
    "id",
    "enabled",
    "owner_hash",
    "claim_until",
    "heartbeat_at",
    "circuit_until",
    "consecutive_failures",
    "time_block",
    "pending_instance_id",
    "pending_generation",
    "pending_owner_hash",
    "pending_binding_revision",
    "pending_binding_hash",
    "pending_deadline",
}
_AUDIT_COLUMNS = {
    "actor_user_id",
    "action",
    "object_type",
    "result",
    "source_ip",
    "change_summary",
    "occurred_at",
}
_RUNTIME_COLUMNS = {
    "runtime_reported_at",
    "runtime_capability_enabled",
    "runtime_report_version",
    "runtime_report",
}


def _null_default(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, str) or len(value) > 64:
        return False
    value = value.strip()
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value.upper() == "NULL"


def _runtime_type(name: str, value: object) -> bool:
    if name == "runtime_reported_at":
        return type(value) is mysql.DATETIME and value.fsp == 6
    if name == "runtime_capability_enabled":
        return isinstance(value, types.Boolean) or (
            type(value) is mysql.TINYINT and value.display_width == 1 and not value.unsigned
        )
    if name == "runtime_report_version":
        return type(value) in (types.Integer, types.INTEGER, mysql.INTEGER) and not getattr(
            value, "unsigned", False
        )
    return name == "runtime_report" and type(value) in (types.JSON, mysql.JSON)


def require_backend_control_schema(
    inspector: Inspector, connection: Connection | Session, revision: str
) -> None:
    """Preserve 0024 control structure and require C2 provenance at 0025.

    Host and SERVICE preflights carry the same small validator inline because
    the host package does not import application code. Their original event
    columns, indexes and legacy checks remain in their respective entrypoints.
    """
    if revision not in BACKEND_SCHEMA_REVISIONS:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    reflected = {}
    for table, required in (
        ("proxmox_refresh_control", _CONTROL_COLUMNS),
        ("audit_logs", _AUDIT_COLUMNS),
    ):
        if not inspector.has_table(table):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        reflected[table] = {c["name"]: c for c in inspector.get_columns(table)}
        if not required <= reflected[table].keys():
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    singleton = connection.execute(
        text("SELECT COUNT(*) FROM proxmox_refresh_control WHERE id=1")
    ).scalar_one()
    if singleton != 1:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    marker = {c["name"]: c for c in inspector.get_columns("workspace_instances")}.get(
        "registration_source_marker"
    )
    if (
        marker is None
        or not isinstance(marker.get("type"), types.String)
        or marker["type"].length != 36
        or marker.get("nullable") is not True
        or not _null_default(marker.get("default"))
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if revision == "20261016_0025":
        columns = reflected["proxmox_refresh_control"]
        if not columns.keys() >= _RUNTIME_COLUMNS:
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        for name in _RUNTIME_COLUMNS:
            column = columns[name]
            if (
                not _runtime_type(name, column.get("type"))
                or column.get("nullable") is not True
                or "default" not in column
                or not _null_default(column.get("default"))
            ):
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
