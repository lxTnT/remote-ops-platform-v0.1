"""Add persistent Guacamole launch intents for P2-003.

Revision ID: 20260801_0009
Revises: 20260801_0008
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260801_0009"
down_revision: str | None = "20260801_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _current_timestamp_default() -> sa.TextClause:
    dialect_name = op.get_bind().dialect.name
    expression = "CURRENT_TIMESTAMP(6)" if dialect_name == "mysql" else "CURRENT_TIMESTAMP"
    return sa.text(expression)


def _status() -> sa.Enum:
    return sa.Enum(
        "PENDING",
        "CONNECTED",
        "FAILED",
        "EXPIRED",
        name="guacamole_launch_intent_status",
        native_enum=True,
        create_constraint=True,
    )


def upgrade() -> None:
    op.create_table(
        "guacamole_launch_intents",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("lease_id", UUIDBinary(), nullable=False),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("connection_id", sa.String(length=255), nullable=False),
        sa.Column("launch_reference", sa.String(length=255), nullable=False),
        sa.Column("status", _status(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expires_at", _datetime(), nullable=False),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            _datetime(),
            server_default=_current_timestamp_default(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            _datetime(),
            server_default=_current_timestamp_default(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["workspace_leases.id"],
            name="fk_guacamole_launch_intents_lease",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_guacamole_launch_intents"),
        sa.UniqueConstraint(
            "lease_id", "idempotency_key_hash", name="uq_guacamole_launch_intents_key"
        ),
        sa.UniqueConstraint("launch_reference", name="uq_guacamole_launch_intents_reference"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_guacamole_launch_intents_lease_status",
        "guacamole_launch_intents",
        ["lease_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_guacamole_launch_intents_expires_at",
        "guacamole_launch_intents",
        ["expires_at"],
        unique=False,
    )


def downgrade() -> None:
    # MySQL refuses to drop an index while it is backing a foreign key
    # (error 1553).  ``lease_id`` is the leading column of an explicit index,
    # so remove the foreign key before dropping indexes.  SQLite permits the
    # existing index-first order and does not support ``drop_constraint``
    # outside a batch operation; retain that path for the SQLite tests.
    if op.get_bind().dialect.name == "mysql":
        op.drop_constraint(
            "fk_guacamole_launch_intents_lease",
            "guacamole_launch_intents",
            type_="foreignkey",
        )
    op.drop_index(
        "ix_guacamole_launch_intents_expires_at", table_name="guacamole_launch_intents"
    )
    op.drop_index(
        "ix_guacamole_launch_intents_lease_status", table_name="guacamole_launch_intents"
    )
    op.drop_table("guacamole_launch_intents")
