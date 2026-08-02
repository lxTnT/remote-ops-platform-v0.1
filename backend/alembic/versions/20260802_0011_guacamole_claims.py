"""Add API-owned one-time Gateway control claims for P2-003C.

Revision ID: 20260802_0011
Revises: 20260801_0010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260802_0011"
down_revision: str | None = "20260801_0010"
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
        "guacamole_launch_claims",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("lease_id", UUIDBinary(), nullable=False),
        sa.Column("launch_reference", sa.String(length=255), nullable=False),
        sa.Column("redeem_attempt_id", UUIDBinary(), nullable=False),
        sa.Column("operation", sa.String(length=20), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("claim_expires_at", _datetime(), nullable=False),
        sa.Column("browser_session_digest", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["workspace_leases.id"],
            name="fk_guacamole_launch_claims_lease",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_guacamole_launch_claims"),
        sa.UniqueConstraint(
            "launch_reference",
            "redeem_attempt_id",
            "operation",
            name="uq_guacamole_launch_claim_attempt",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_guacamole_launch_claims_launch_status",
        "guacamole_launch_claims",
        ["launch_reference", "state"],
    )
    op.create_index(
        "ix_guacamole_launch_claims_expires_at",
        "guacamole_launch_claims",
        ["claim_expires_at"],
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "mysql":
        op.drop_constraint(
            "fk_guacamole_launch_claims_lease",
            "guacamole_launch_claims",
            type_="foreignkey",
        )
    op.drop_index("ix_guacamole_launch_claims_expires_at", table_name="guacamole_launch_claims")
    op.drop_index("ix_guacamole_launch_claims_launch_status", table_name="guacamole_launch_claims")
    op.drop_table("guacamole_launch_claims")
