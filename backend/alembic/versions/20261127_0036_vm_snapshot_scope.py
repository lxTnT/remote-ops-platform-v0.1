"""Bind new snapshot ledger entries to the complete Windows asset ownership set."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "20261127_0036"
down_revision = "20261127_0035"
branch_labels = depends_on = None

TABLE = "vm_snapshot_scope_bindings"


def upgrade():
    offline = op.get_context().as_sql
    if offline or not sa.inspect(op.get_bind()).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column(
                "operation_id",
                sa.LargeBinary().with_variant(mysql.BINARY(16), "mysql"),
                sa.ForeignKey("vm_snapshot_operations.id", ondelete="RESTRICT"),
                primary_key=True,
                nullable=False,
            ),
            sa.Column("scope_fingerprint", sa.String(64), nullable=False),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )
    elif op.get_bind().scalar(sa.text("SELECT 1 FROM vm_snapshot_scope_bindings LIMIT 1")):
        raise RuntimeError("Unexpected snapshot ownership data before upgrade")
    if not offline:
        from app.vm_snapshot_schema import require_snapshot_scope_schema

        require_snapshot_scope_schema(sa.inspect(op.get_bind()), revision)


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Snapshot scope downgrade requires online verification")
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE):
        if bind.scalar(sa.text("SELECT 1 FROM vm_snapshot_scope_bindings LIMIT 1")):
            raise RuntimeError("Retain the snapshot ownership bindings")
        op.drop_table(TABLE)
