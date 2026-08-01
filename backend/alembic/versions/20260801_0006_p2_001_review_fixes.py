"""Add P2-001 renewal idempotency and compatibility metadata.

Revision ID: 20260801_0006
Revises: 20260801_0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260801_0006"
down_revision: str | None = "20260801_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _current_timestamp_default() -> sa.TextClause:
    dialect_name = op.get_bind().dialect.name
    expression = "CURRENT_TIMESTAMP(6)" if dialect_name == "mysql" else "CURRENT_TIMESTAMP"
    return sa.text(expression)


def upgrade() -> None:
    op.add_column(
        "workspace_instances", sa.Column("compatibility_key", sa.String(length=255), nullable=True)
    )
    op.add_column(
        "workspace_leases",
        sa.Column(
            "force_release_requested",
            sa.Boolean(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.create_table(
        "workspace_lease_renewals",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("lease_id", UUIDBinary(), nullable=False),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=False),
        sa.Column("requested_duration_minutes", sa.Integer(), nullable=True),
        sa.Column("requested_end_at", _datetime(), nullable=True),
        sa.Column("result_expected_end_at", _datetime(), nullable=False),
        sa.Column("result_version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            _datetime(),
            server_default=_current_timestamp_default(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["workspace_leases.id"],
            name="fk_workspace_lease_renewals_lease",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_workspace_lease_renewals"),
        sa.UniqueConstraint(
            "lease_id", "idempotency_key_hash", name="uq_workspace_lease_renewals_key"
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_workspace_lease_renewals_lease_id",
        "workspace_lease_renewals",
        ["lease_id"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_lease_renewals_created_at",
        "workspace_lease_renewals",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    # MySQL refuses to drop an index while it is backing a foreign key
    # (error 1553).  The explicit ``lease_id`` index is required by the
    # ``fk_workspace_lease_renewals_lease`` constraint, so remove that
    # constraint before dropping the indexes.  SQLite permits the existing
    # index-first order and does not support ``drop_constraint`` outside a
    # batch operation; retain that path for the SQLite migration tests.
    if op.get_bind().dialect.name == "mysql":
        op.drop_constraint(
            "fk_workspace_lease_renewals_lease",
            "workspace_lease_renewals",
            type_="foreignkey",
        )
    op.drop_index("ix_workspace_lease_renewals_created_at", table_name="workspace_lease_renewals")
    op.drop_index("ix_workspace_lease_renewals_lease_id", table_name="workspace_lease_renewals")
    op.drop_table("workspace_lease_renewals")
    op.drop_column("workspace_leases", "force_release_requested")
    op.drop_column("workspace_instances", "compatibility_key")
