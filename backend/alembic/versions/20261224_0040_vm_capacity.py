"""Keep node policy, bounded capacity history and per-asset enrollment separate."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.vm_capacity_schema import require_vm_capacity_schema

revision = "20261224_0040"
down_revision = "20261222_0039"
branch_labels = depends_on = None


def tables():
    uuid = sa.LargeBinary().with_variant(mysql.BINARY(16), "mysql")
    instant = mysql.DATETIME(fsp=6)
    return {
        "vm_capacity_nodes": (
            sa.Column("node", sa.String(128), primary_key=True),
            sa.Column("revision", sa.Integer, nullable=False),
            sa.Column("policy", sa.JSON, nullable=False),
            sa.Column("observation", sa.JSON, nullable=False),
            sa.Column("sampled_at", instant, nullable=True),
            sa.Column("dispatch", sa.JSON, nullable=False),
        ),
        "vm_capacity_samples": (
            sa.Column("node", sa.String(128), primary_key=True),
            sa.Column("bucket_at", instant, primary_key=True),
            sa.Column("metrics", sa.JSON, nullable=False),
        ),
        "vm_power_enrollments": (
            sa.Column("instance_id", uuid, primary_key=True),
            sa.Column("mode", sa.String(16), nullable=False),
            sa.Column("target_digest", sa.String(64), nullable=False),
            sa.Column("environment_id", uuid, nullable=False),
            sa.Column("confirmed_at", instant, nullable=False),
            sa.Column("exclusive", sa.Boolean, nullable=False),
        ),
    }


def _nonempty(bind, name):
    return bind.scalar(sa.select(1).select_from(sa.table(name)).limit(1)) is not None


def upgrade():
    offline = op.get_context().as_sql
    bind = op.get_bind()
    for name, columns in tables().items():
        if offline or not sa.inspect(bind).has_table(name):
            op.create_table(name, *columns, mysql_engine="InnoDB", mysql_charset="utf8mb4")
        elif _nonempty(bind, name):
            raise RuntimeError("VM_CAPACITY_PREEXISTING_DATA")
    if not offline:
        require_vm_capacity_schema(sa.inspect(bind), revision)


def downgrade():
    # Never discard policies, history or evidence of an in-flight external operation.
    if op.get_context().as_sql:
        raise RuntimeError("VM_CAPACITY_DOWNGRADE_REQUIRES_ONLINE_CHECK")
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = [name for name in tables() if inspector.has_table(name)]
    if any(_nonempty(bind, name) for name in existing):
        raise RuntimeError("VM_CAPACITY_RETAIN_WITH_COMPATIBLE_RELEASE")
    for query in (
        "SELECT 1 FROM vm_power_controls WHERE enabled=1 OR wake_request_id IS NOT NULL "
        "OR phase NOT IN ('ONLINE','PARKED') LIMIT 1",
        "SELECT 1 FROM vm_power_operations WHERE state NOT IN ('SUCCEEDED','FAILED') LIMIT 1",
        "SELECT 1 FROM workspace_lease_acquisitions WHERE result_error_code='WORKSPACE_STARTING' "
        "AND lease_id IS NULL LIMIT 1",
        "SELECT 1 FROM vm_snapshot_operations WHERE active_instance_id IS NOT NULL "
        "OR state NOT IN ('SUCCEEDED','FAILED') LIMIT 1",
    ):
        if bind.scalar(sa.text(query)) is not None:
            raise RuntimeError("VM_CAPACITY_DOWNGRADE_BUSY")
    for name in reversed(existing):
        op.drop_table(name)
