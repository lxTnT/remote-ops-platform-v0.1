"""Add idempotency storage for controlled administrator release retry.

Revision ID: 20260820_0018
Revises: 20260820_0017
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20260820_0018"
down_revision: str | None = "20260820_0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "workspace_leases",
        sa.Column("release_retry_key_hash", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("workspace_leases", "release_retry_key_hash")
