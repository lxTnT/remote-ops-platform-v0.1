"""Read-only capacity contract, also embedded in host and SERVICE preflights."""

from sqlalchemy.engine.reflection import Inspector

CAPACITY_REVISION = "20261224_0040"


def capacity_tables() -> dict[str, dict[str, str]]:
    return {
        "vm_capacity_nodes": {
            "node": "varchar(128)",
            "revision": "int",
            "policy": "json",
            "observation": "json",
            "sampled_at": "datetime(6)?",
            "dispatch": "json",
        },
        "vm_capacity_samples": {
            "node": "varchar(128)",
            "bucket_at": "datetime(6)",
            "metrics": "json",
        },
        "vm_power_enrollments": {
            "instance_id": "binary(16)",
            "mode": "varchar(16)",
            "target_digest": "varchar(64)",
            "environment_id": "binary(16)",
            "confirmed_at": "datetime(6)",
            "exclusive": "tinyint(1)",
        },
    }


def require_vm_capacity_schema(inspector: Inspector, revision: str) -> None:
    if revision != CAPACITY_REVISION:
        return
    dialect = inspector.bind.dialect
    aliases = {"integer": "int"}
    if dialect.name == "sqlite":
        aliases.update({"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"})
    for table, expected in capacity_tables().items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        if dialect.name == "mysql":
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        observed = {}
        for column in inspector.get_columns(table):
            kind = column["type"].compile(dialect=dialect).lower()
            observed[column["name"]] = aliases.get(kind, kind) + ("?" if column["nullable"] else "")
            if (
                column["default"] is not None
                or column.get("computed") is not None
                or column.get("autoincrement") is True
            ):
                raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        primary = ["node", "bucket_at"] if table == "vm_capacity_samples" else [next(iter(expected))]
        if (
            observed != expected
            or inspector.get_pk_constraint(table)["constrained_columns"] != primary
            or inspector.get_unique_constraints(table)
            or inspector.get_indexes(table)
            or inspector.get_foreign_keys(table)
        ):
            raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
