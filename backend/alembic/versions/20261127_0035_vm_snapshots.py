"""Persist platform-owned VM disk snapshots, their requests and exclusive reservations."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "20261127_0035"
down_revision = "20261127_0034"
branch_labels = depends_on = None


def uuid(name, *, pk=False, nullable=False, parent=None):
    references = [sa.ForeignKey(parent + ".id", ondelete="RESTRICT")] if parent else []
    return sa.Column(
        name,
        sa.LargeBinary().with_variant(mysql.BINARY(16), "mysql"),
        *references,
        primary_key=pk,
        nullable=nullable,
    )


def tables():
    ts = mysql.DATETIME(fsp=6)
    return {
        "vm_snapshot_capabilities": [
            uuid("instance_id", pk=True, parent="workspace_instances"),
            sa.Column("target_digest", sa.String(64), nullable=False),
            sa.Column("observed_at", ts, nullable=False),
            sa.Column("error_code", sa.String(64)),
        ],
        "vm_snapshot_operations": [
            uuid("id", pk=True),
            uuid("snapshot_id"),
            uuid("instance_id", parent="workspace_instances"),
            uuid("active_instance_id", nullable=True),
            uuid("environment_id"),
            uuid("actor_id", parent="users"),
            sa.Column("target_digest", sa.String(64), nullable=False),
            sa.Column("action", sa.String(8), nullable=False),
            sa.Column("state", sa.String(16), nullable=False),
            sa.Column("purpose", sa.String(200), nullable=False),
            sa.Column("task_upid", sa.String(255)),
            sa.Column("original_running", sa.Boolean()),
            sa.Column("pve_snapshot_time", sa.BigInteger()),
            sa.Column("error_code", sa.String(64)),
            sa.Column("created_at", ts, nullable=False),
            sa.Column("updated_at", ts, nullable=False),
            sa.Column("finished_at", ts),
            sa.UniqueConstraint("active_instance_id", name="uq_vm_snapshot_active_asset"),
        ],
    }


def upgrade():
    offline = op.get_context().as_sql
    for name, columns in tables().items():
        if offline or not sa.inspect(op.get_bind()).has_table(name):
            op.create_table(name, *columns, mysql_engine="InnoDB", mysql_charset="utf8mb4")
        elif op.get_bind().scalar(sa.text(f"SELECT 1 FROM {name} LIMIT 1")):
            raise RuntimeError("Nonempty pre-existing VM snapshot ledger")
    idx = "ix_vm_snapshot_asset_time"
    if offline or idx not in {
        i["name"] for i in sa.inspect(op.get_bind()).get_indexes("vm_snapshot_operations")
    }:
        op.create_index(idx, "vm_snapshot_operations", ["instance_id", "created_at"])
    if not offline:
        from app.vm_snapshot_schema import require_vm_snapshot_schema

        require_vm_snapshot_schema(sa.inspect(op.get_bind()), revision)


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("VM snapshot downgrade requires online verification")
    bind = op.get_bind()
    if sa.inspect(bind).has_table("vm_snapshot_operations") and bind.scalar(
        sa.text("SELECT 1 FROM vm_snapshot_operations LIMIT 1")
    ):
        raise RuntimeError("Retain the snapshot ownership and operation history")
    for name in reversed(tables()):
        if sa.inspect(bind).has_table(name):
            op.drop_table(name)
