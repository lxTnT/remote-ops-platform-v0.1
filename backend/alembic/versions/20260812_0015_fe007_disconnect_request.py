"""Persist the FE-007 user disconnect request witness.

Revision ID: 20260812_0015
Revises: 20260807_0014
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision: str = "20260812_0015"
down_revision: str | None = "20260807_0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def upgrade() -> None:
    op.add_column(
        "workspace_leases",
        sa.Column("disconnect_requested_at", _datetime(), nullable=True),
    )
    op.add_column(
        "workspace_leases",
        sa.Column("disconnect_request_key_hash", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_workspace_leases_disconnect_requested_at",
        "workspace_leases",
        ["disconnect_requested_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workspace_leases_disconnect_requested_at", table_name="workspace_leases"
    )
    op.drop_column("workspace_leases", "disconnect_request_key_hash")
    op.drop_column("workspace_leases", "disconnect_requested_at")
