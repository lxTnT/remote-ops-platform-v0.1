"""Add P2-001 lease-acquisition idempotency outcomes.

Revision ID: 20260801_0007
Revises: 20260801_0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260801_0007"
down_revision: str | None = "20260801_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _current_timestamp_default() -> sa.TextClause:
    dialect_name = op.get_bind().dialect.name
    expression = "CURRENT_TIMESTAMP(6)" if dialect_name == "mysql" else "CURRENT_TIMESTAMP"
    return sa.text(expression)


def upgrade() -> None:
    op.create_table(
        "workspace_lease_acquisitions",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("user_id", UUIDBinary(), nullable=False),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("lease_id", UUIDBinary(), nullable=True),
        sa.Column("result_error_code", sa.String(length=64), nullable=True),
        sa.Column("result_status_code", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            _datetime(),
            server_default=_current_timestamp_default(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_workspace_lease_acquisitions_user",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["workspace_leases.id"],
            name="fk_workspace_lease_acquisitions_lease",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_workspace_lease_acquisitions"),
        sa.UniqueConstraint(
            "user_id", "idempotency_key_hash", name="uq_workspace_lease_acquisitions_key"
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_workspace_lease_acquisitions_user_id",
        "workspace_lease_acquisitions",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_lease_acquisitions_lease_id",
        "workspace_lease_acquisitions",
        ["lease_id"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_lease_acquisitions_created_at",
        "workspace_lease_acquisitions",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    # MySQL refuses to drop an index while it is backing a foreign key
    # (error 1553).  Drop both constraints first; SQLite's dialect does not
    # support ``drop_constraint`` directly, so it keeps the original path.
    if op.get_bind().dialect.name == "mysql":
        op.drop_constraint(
            "fk_workspace_lease_acquisitions_lease",
            "workspace_lease_acquisitions",
            type_="foreignkey",
        )
        op.drop_constraint(
            "fk_workspace_lease_acquisitions_user",
            "workspace_lease_acquisitions",
            type_="foreignkey",
        )
    op.drop_index(
        "ix_workspace_lease_acquisitions_created_at",
        table_name="workspace_lease_acquisitions",
    )
    op.drop_index(
        "ix_workspace_lease_acquisitions_lease_id",
        table_name="workspace_lease_acquisitions",
    )
    op.drop_index(
        "ix_workspace_lease_acquisitions_user_id",
        table_name="workspace_lease_acquisitions",
    )
    op.drop_table("workspace_lease_acquisitions")
