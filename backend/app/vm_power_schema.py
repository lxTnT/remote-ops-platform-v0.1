"""Reviewed additive VM power schema for application and deployment preflights."""

from sqlalchemy.engine.interfaces import Dialect, ReflectedColumn
from sqlalchemy.engine.reflection import Inspector


def power_schema_definition() -> tuple[
    dict[str, dict[str, str]], dict[str, dict[str, tuple[str, ...]]], dict[str, dict[str, str]]
]:
    # A trailing '?' denotes a nullable column. All four tables start empty.
    columns = {
        "vm_power_policy": {"id": "int", "revision": "int", "idle_minutes": "int"},
        "vm_power_controls": {
            "instance_id": "binary(16)",
            "enabled": "tinyint(1)",
            "revision": "int",
            "node": "varchar(128)",
            "vm_id": "int",
            "connection_id": "varchar(255)",
            "target_digest": "varchar(64)",
            "scope_environment_id": "binary(16)?",
            "capability_observed_at": "datetime(6)",
            "phase": "varchar(16)",
            "idle_due_at": "datetime(6)?",
            "wake_request_id": "binary(16)?",
            "operation_id": "binary(16)?",
            "last_error": "varchar(64)?",
        },
        "vm_power_operations": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "node": "varchar(128)",
            "vm_id": "int",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "issued_at": "datetime(6)",
            "completed_at": "datetime(6)?",
            "task_upid": "varchar(255)?",
            "error": "varchar(64)?",
        },
        "workspace_wake_requests": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "environment_id": "binary(16)",
            "duration_minutes": "int",
            "reason": "varchar(500)",
            "ticket_no": "varchar(128)?",
            "deadline_at": "datetime(6)",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_power_controls": {"ix_vm_power_due": ("phase", "idle_due_at")},
        "vm_power_operations": {"ix_vm_power_node_running": ("node", "action", "state")},
    }
    parents = {
        "vm_power_controls": {"instance_id": "workspace_instances"},
        "vm_power_operations": {"instance_id": "workspace_instances"},
        "workspace_wake_requests": {
            "id": "workspace_lease_acquisitions",
            "instance_id": "workspace_instances",
            "environment_id": "remote_environments",
        },
    }
    return columns, indexes, parents


def require_power_schema(inspector: Inspector, revision: str) -> None:
    if revision not in {
        "20261127_0033",
        "20261127_0034",
        "20261127_0035",
        "20261127_0036",
        "20261204_0037",
        "20261208_0038",
        "20261222_0039",
        "20261224_0040", "20261226_0041",
    }:
        return
    from sqlalchemy.dialects import mysql, sqlite

    columns, indexes, parents = power_schema_definition()
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    aliases = {"integer": "int"}
    if not is_mysql:
        aliases.update({"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"})
    if revision != "20261127_0033":
        for name, specs in (
            ("workspace_instances", {"vm_power_enabled": "1", "vm_power_revision": "0"}),
            ("resource_onboarding_operations", {"vm_power_enabled": "1"}),
        ):
            observed_columns = {c["name"]: c for c in inspector.get_columns(name)}
            for column, default in specs.items():
                require_preference_column(observed_columns.get(column), dialect, column, default)
    for table, expected in columns.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        if is_mysql:
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        observed = {}
        for col in inspector.get_columns(table):
            kind = col["type"].compile(dialect=dialect).lower()
            observed[col["name"]] = aliases.get(kind, kind) + ("?" if col["nullable"] else "")
            if col.get("default") is not None:
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        if observed != expected or inspector.get_pk_constraint(table)["constrained_columns"] != [
            next(iter(expected))
        ]:
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        present = {}
        for index in inspector.get_indexes(table):
            if index.get("unique") or index.get("dialect_options", {}).get("mysql_length"):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
            present[index["name"]] = tuple(index["column_names"])
        if (
            inspector.get_unique_constraints(table)
            or not indexes.get(table, {}).items() <= present.items()
        ):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        edges = {}
        for fk in inspector.get_foreign_keys(table):
            options = fk.get("options") or {}
            allowed = {None, "RESTRICT", "NO ACTION"}
            if (
                fk["referred_columns"] != ["id"]
                or len(fk["constrained_columns"]) != 1
                or fk.get("referred_schema")
                not in {None, getattr(inspector, "default_schema_name", None)}
                or options.get("ondelete") not in allowed
                or options.get("onupdate") not in allowed
            ):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
            edges[fk["constrained_columns"][0]] = fk["referred_table"]
        if edges != parents.get(table, {}):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")


def require_preference_column(
    column: ReflectedColumn | None, dialect: Dialect, name: str, default: str
) -> None:
    if column is None or column["nullable"] or str(column["default"]).strip("'") != default:
        raise RuntimeError("VM_POWER_SCHEMA_INVALID")
    kind = column["type"].compile(dialect=dialect).lower()
    expected = ("tinyint(1)", "boolean") if name == "vm_power_enabled" else ("integer", "int")
    if kind not in expected:
        raise RuntimeError("VM_POWER_SCHEMA_INVALID")
