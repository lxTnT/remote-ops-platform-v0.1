"""Persist the short-lived, server-side P2-003E readiness witness.

Revision ID: 20260807_0013
Revises: 20260802_0012
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260807_0013"
down_revision: str | None = "20260802_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def upgrade() -> None:
    op.create_table(
        "p2_003e_readiness_gates",
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("remote_environment_id", UUIDBinary(), nullable=False),
        sa.Column("workspace_instance_id", UUIDBinary(), nullable=False),
        sa.Column("operator_user_id", UUIDBinary(), nullable=False),
        sa.Column("fixture_digest", sa.String(length=64), nullable=False),
        sa.Column("catalog_digest", sa.String(length=64), nullable=False),
        sa.Column("validated_at", _datetime(), nullable=False),
        sa.Column("expires_at", _datetime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["remote_environment_id"],
            ["remote_environments.id"],
            name="fk_p2_003e_readiness_gates_remote_environment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_instance_id"],
            ["workspace_instances.id"],
            name="fk_p2_003e_readiness_gates_workspace_instance",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["operator_user_id"],
            ["users.id"],
            name="fk_p2_003e_readiness_gates_operator",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("purpose", name="pk_p2_003e_readiness_gates"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_p2_003e_readiness_gates_expires_at",
        "p2_003e_readiness_gates",
        ["expires_at"],
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "mysql":
        for name in (
            "fk_p2_003e_readiness_gates_operator",
            "fk_p2_003e_readiness_gates_workspace_instance",
            "fk_p2_003e_readiness_gates_remote_environment",
        ):
            op.drop_constraint(name, "p2_003e_readiness_gates", type_="foreignkey")
    op.drop_index("ix_p2_003e_readiness_gates_expires_at", table_name="p2_003e_readiness_gates")
    op.drop_table("p2_003e_readiness_gates")
