"""Persist every administrator release-retry idempotency outcome.

Revision ID: 20260820_0019
Revises: 20260820_0018
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260820_0019"
down_revision: str | None = "20260820_0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _current_timestamp_default() -> sa.TextClause:
    expression = (
        "CURRENT_TIMESTAMP(6)"
        if op.get_bind().dialect.name == "mysql"
        else "CURRENT_TIMESTAMP"
    )
    return sa.text(expression)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("workspace_lease_release_retries"):
        op.create_table(
            "workspace_lease_release_retries",
            sa.Column("id", UUIDBinary(), nullable=False),
            sa.Column("lease_id", UUIDBinary(), nullable=False),
            sa.Column("idempotency_key_hash", sa.String(length=64), nullable=False),
            sa.Column("release_generation", sa.Integer(), nullable=True),
            sa.Column("rearmed_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "created_at",
                _datetime(),
                nullable=False,
                server_default=_current_timestamp_default(),
            ),
            # Deliberately no physical FK: these audit outcomes must remain
            # retainable while an additive compatibility rollback removes the
            # live workspace tables.  The application model still validates
            # lease ownership before writing a record.
            sa.PrimaryKeyConstraint("id", name="pk_workspace_lease_release_retries"),
            sa.UniqueConstraint(
                "lease_id",
                "idempotency_key_hash",
                name="uq_workspace_lease_release_retry_key",
            ),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )
    index_names = {
        index["name"]
        for index in sa.inspect(bind).get_indexes("workspace_lease_release_retries")
    }
    if "ix_workspace_lease_release_retries_lease_id" not in index_names:
        op.create_index(
            "ix_workspace_lease_release_retries_lease_id",
            "workspace_lease_release_retries",
            ["lease_id"],
        )
    if "ix_workspace_lease_release_retries_created_at" not in index_names:
        op.create_index(
            "ix_workspace_lease_release_retries_created_at",
            "workspace_lease_release_retries",
            ["created_at"],
        )


def downgrade() -> None:
    # Release-retry outcomes are audit evidence.  Keep the table and rows when
    # Alembic moves to the compatibility revision; upgrade is idempotent.
    return
