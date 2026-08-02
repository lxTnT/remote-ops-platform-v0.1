"""Persist post-commit Gateway revoke commands for terminal leases.

Revision ID: 20260802_0012
Revises: 20260802_0011
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260802_0012"
down_revision: str | None = "20260802_0011"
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
        "guacamole_revoke_outbox",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("lease_id", UUIDBinary(), nullable=False),
        sa.Column("launch_reference", sa.String(length=255), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            _datetime(),
            server_default=_current_timestamp_default(),
            nullable=False,
        ),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", _datetime(), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column("delivered_at", _datetime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["workspace_leases.id"],
            name="fk_guacamole_revoke_outbox_lease",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_guacamole_revoke_outbox"),
        sa.UniqueConstraint(
            "lease_id", "launch_reference", name="uq_guacamole_revoke_outbox_reference"
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_guacamole_revoke_outbox_status_next",
        "guacamole_revoke_outbox",
        ["status", "next_attempt_at"],
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "mysql":
        op.drop_constraint(
            "fk_guacamole_revoke_outbox_lease",
            "guacamole_revoke_outbox",
            type_="foreignkey",
        )
    op.drop_index("ix_guacamole_revoke_outbox_status_next", table_name="guacamole_revoke_outbox")
    op.drop_table("guacamole_revoke_outbox")
