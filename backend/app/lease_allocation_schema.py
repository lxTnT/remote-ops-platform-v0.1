"""Schema contract for the asset identity recorded on each new lease."""

from sqlalchemy.engine.reflection import Inspector

LEASE_ALLOCATION_REVISION = "20261208_0038"


def require_lease_allocation_schema(inspector: Inspector, revision: str) -> None:
    if revision not in {LEASE_ALLOCATION_REVISION, "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    columns = {column["name"]: column for column in inspector.get_columns("workspace_leases")}
    for name, column_types in (
        ("allocated_proxmox_vm_id", {"integer", "int"}),
        ("allocated_vm_name", {"varchar(255)"}),
    ):
        column = columns.get(name)
        if (
            column is None
            or not column["nullable"]
            or column["default"] is not None
            or column.get("computed") is not None
            or column.get("autoincrement") is True
            or column["type"].compile(dialect=inspector.bind.dialect).lower() not in column_types
        ):
            raise RuntimeError("LEASE_ALLOCATION_SCHEMA_INVALID")
