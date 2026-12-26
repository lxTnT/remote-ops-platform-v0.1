"""Add verified management NIC policies and restart-safe acquisition steps."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.vm_capacity_schema import network_tables, require_vm_capacity_schema

revision = "20261226_0041"
down_revision = "20261224_0040"
branch_labels = depends_on = None


def _type(spec):
    if spec.startswith("varchar("):
        return sa.String(int(spec[8:-1]))
    return {
        "binary(16)": sa.LargeBinary().with_variant(mysql.BINARY(16), "mysql"),
        "datetime(6)": mysql.DATETIME(fsp=6),
        "tinyint(1)": sa.Boolean(),
        "int": sa.Integer(),
    }[spec]


def upgrade():
    bind = op.get_bind()
    offline = op.get_context().as_sql
    for name, fields in network_tables().items():
        if not offline and sa.inspect(bind).has_table(name):
            if bind.scalar(sa.select(1).select_from(sa.table(name)).limit(1)) is not None:
                raise RuntimeError("VM_NETWORK_PREEXISTING_DATA")
            continue
        columns = [
            sa.Column(key, _type(spec.rstrip("?")), primary_key=i == 0, nullable=spec.endswith("?"))
            for i, (key, spec) in enumerate(fields.items())
        ]
        op.create_table(name, *columns, mysql_engine="InnoDB", mysql_charset="utf8mb4")
    if not offline:
        require_vm_capacity_schema(sa.inspect(bind), revision)


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("VM_NETWORK_DOWNGRADE_REQUIRES_ONLINE_CHECK")
    bind = op.get_bind()
    for name in network_tables():
        if bind.scalar(sa.select(1).select_from(sa.table(name)).limit(1)) is not None:
            raise RuntimeError("VM_NETWORK_RETAIN_WITH_COMPATIBLE_RELEASE")
    if bind.scalar(
        sa.text(
            "SELECT 1 FROM workspace_lease_acquisitions WHERE lease_id IS NULL "
            "AND result_error_code='WORKSPACE_STARTING' LIMIT 1"
        )
    ):
        raise RuntimeError("VM_NETWORK_DOWNGRADE_BUSY")
    for name in reversed(network_tables()):
        op.drop_table(name)
