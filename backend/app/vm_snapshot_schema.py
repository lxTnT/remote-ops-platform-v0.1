"""Runtime validation of the additive asset snapshot ledger."""

from sqlalchemy.engine.reflection import Inspector


def snapshot_schema_definition() -> tuple[
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
]:
    columns = {
        "vm_snapshot_capabilities": {
            "instance_id": "binary(16)",
            "target_digest": "varchar(64)",
            "observed_at": "datetime(6)",
            "error_code": "varchar(64)?",
        },
        "vm_snapshot_operations": {
            "id": "binary(16)",
            "snapshot_id": "binary(16)",
            "instance_id": "binary(16)",
            "active_instance_id": "binary(16)?",
            "environment_id": "binary(16)",
            "actor_id": "binary(16)",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "purpose": "varchar(200)",
            "task_upid": "varchar(255)?",
            "original_running": "tinyint(1)?",
            "pve_snapshot_time": "bigint?",
            "error_code": "varchar(64)?",
            "created_at": "datetime(6)",
            "updated_at": "datetime(6)",
            "finished_at": "datetime(6)?",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"ix_vm_snapshot_asset_time": ("instance_id", "created_at")}
    }
    parents = {
        "vm_snapshot_capabilities": {"instance_id": "workspace_instances"},
        "vm_snapshot_operations": {"instance_id": "workspace_instances", "actor_id": "users"},
    }
    uniques: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"uq_vm_snapshot_active_asset": ("active_instance_id",)}
    }
    return columns, indexes, parents, uniques


def require_vm_snapshot_schema(inspector: Inspector, revision: str) -> None:
    if revision not in {
        "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"
    }:
        return
    from sqlalchemy.dialects import mysql, sqlite

    columns, indexes, parents, uniques = snapshot_schema_definition()
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    aliases = (
        {}
        if is_mysql
        else {"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"}
    )
    for table, expected in columns.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        if is_mysql:
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        shape = {}
        for col in inspector.get_columns(table):
            typ = col["type"].compile(dialect=dialect).lower()
            shape[col["name"]] = aliases.get(typ, typ) + ("?" if col["nullable"] else "")
            if col.get("default") is not None:
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        if shape != expected or inspector.get_pk_constraint(table)["constrained_columns"] != [
            next(iter(expected))
        ]:
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        unique = {
            i["name"]: tuple(i["column_names"]) for i in inspector.get_unique_constraints(table)
        }
        present: dict[str, tuple[str, ...]] = {}
        for idx in inspector.get_indexes(table):
            if not isinstance(idx.get("name"), str) or idx.get("dialect_options", {}).get(
                "mysql_length"
            ):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            names = tuple(c for c in idx["column_names"] if isinstance(c, str))
            if len(names) != len(idx["column_names"]):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            (unique if idx.get("unique") else present)[str(idx["name"])] = names
        if (
            unique != uniques.get(table, {})
            or not indexes.get(table, {}).items() <= present.items()
        ):
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        refs = {}
        for fk in inspector.get_foreign_keys(table):
            options = fk.get("options", {})
            if (
                len(fk["constrained_columns"]) != 1
                or fk["referred_columns"] != ["id"]
                or fk.get("referred_schema")
                not in (None, getattr(inspector, "default_schema_name", None))
                or any(
                    options.get(key) not in (None, "NO ACTION", "RESTRICT")
                    for key in ("ondelete", "onupdate")
                )
            ):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            refs[fk["constrained_columns"][0]] = fk["referred_table"]
        if refs != parents[table]:
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")


def require_snapshot_scope_schema(inspector: Inspector, revision: str) -> None:
    if revision not in {"20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy.dialects import mysql, sqlite

    table = "vm_snapshot_scope_bindings"
    if not inspector.has_table(table):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    if is_mysql:
        options = inspector.get_table_options(table)
        if str(options.get("mysql_engine")).lower() != "innodb" or not str(
            options.get("mysql_collate", options.get("mysql_charset", ""))
        ).startswith("utf8mb4"):
            raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    columns = {}
    for item in inspector.get_columns(table):
        if item["nullable"] or item.get("default") is not None:
            raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
        columns[item["name"]] = item["type"].compile(dialect=dialect).lower()
    if columns != {
        "operation_id": "binary(16)" if is_mysql else "blob",
        "scope_fingerprint": "varchar(64)",
    }:
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    if (
        inspector.get_pk_constraint(table)["constrained_columns"] != ["operation_id"]
        or inspector.get_unique_constraints(table)
        or any(i.get("unique") for i in inspector.get_indexes(table))
    ):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    edges = inspector.get_foreign_keys(table)
    if len(edges) != 1:
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    edge = edges[0]
    if (
        edge["constrained_columns"] != ["operation_id"]
        or edge["referred_table"] != "vm_snapshot_operations"
        or edge["referred_columns"] != ["id"]
        or edge.get("referred_schema")
        not in {None, getattr(inspector, "default_schema_name", None)}
        or any(
            edge.get("options", {}).get(key) not in {None, "RESTRICT", "NO ACTION"}
            for key in ("ondelete", "onupdate")
        )
    ):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
