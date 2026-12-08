"""Preserve the VM and asset name selected when a lease is granted."""

import sqlalchemy as sa

from alembic import op
from app.lease_allocation_schema import require_lease_allocation_schema

revision = "20261208_0038"
down_revision = "20261204_0037"
branch_labels = depends_on = None

TABLE = "workspace_leases"
COLUMNS = (
    ("allocated_proxmox_vm_id", sa.Integer()),
    ("allocated_vm_name", sa.String(255)),
)


def _has_recorded_allocations(bind, names):
    leases = sa.table(TABLE, *(sa.column(name) for name in names))
    recorded = sa.select(1).select_from(leases).where(
        sa.or_(*(leases.c[name].is_not(None) for name in names))
    ).limit(1)
    return bind.scalar(recorded) is not None


def upgrade():
    context = op.get_context()
    dialect = context.dialect
    existing = (
        {}
        if context.as_sql
        else {col["name"]: col for col in sa.inspect(op.get_bind()).get_columns(TABLE)}
    )
    missing = []
    present = []
    for name, kind in COLUMNS:
        column = existing.get(name)
        if column is None:
            missing.append(sa.Column(name, kind, nullable=True))
            continue
        actual = column["type"].compile(dialect=dialect).lower()
        expected = kind.compile(dialect=dialect).lower()
        if actual == "int":
            actual = "integer"
        if (
            actual != expected
            or not column["nullable"]
            or column["default"] is not None
            or column.get("computed") is not None
            or column.get("autoincrement") is True
        ):
            raise RuntimeError("LEASE_ALLOCATION_SCHEMA_INVALID")
        present.append(name)
    if present and _has_recorded_allocations(op.get_bind(), present):
        raise RuntimeError("LEASE_ALLOCATION_PREEXISTING_DATA")
    if dialect.name == "mysql" and missing:
        # Issue both ADD clauses in one atomic MySQL DDL statement. A previously
        # issued migration that stopped after one valid ADD only needs the other.
        clauses = [
            f"ADD COLUMN {sa.schema.CreateColumn(col).compile(dialect=dialect)}"
            for col in missing
        ]
        op.execute(f"ALTER TABLE {TABLE} {', '.join(clauses)}")
    else:
        for column in missing:
            op.add_column(TABLE, column)
    if not context.as_sql:
        require_lease_allocation_schema(sa.inspect(op.get_bind()), revision)


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Lease allocation downgrade requires online verification")
    bind = op.get_bind()
    existing = {col["name"] for col in sa.inspect(bind).get_columns(TABLE)}
    names = [name for name, _ in COLUMNS if name in existing]
    if not names:
        return
    if _has_recorded_allocations(bind, names):
        raise RuntimeError("Retain recorded lease allocations with a compatible release")
    if bind.dialect.name == "mysql":
        clauses = [f"DROP COLUMN {name}" for name in names]
        op.execute(f"ALTER TABLE {TABLE} {', '.join(clauses)}")
    else:
        for name in names:
            op.drop_column(TABLE, name)
