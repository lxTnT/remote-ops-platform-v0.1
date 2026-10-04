"""Add nullable FE-014 runtime observations without changing control state."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "20261003_0024"
down_revision = "20260913_0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in (
        sa.Column("runtime_reported_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("runtime_capability_enabled", sa.Boolean(), nullable=True),
        sa.Column("runtime_report_version", sa.Integer(), nullable=True),
        sa.Column("runtime_report", sa.JSON(none_as_null=True), nullable=True),
    ):
        op.add_column("proxmox_refresh_control", column)


def downgrade() -> None:
    raise RuntimeError("FE014_A0_COMPATIBILITY_ROLLBACK_REQUIRED")
