"""Bind controlled launches to the Guacamole catalog digest.

Revision ID: 0002_catalog_binding
Revises: 0001_gateway_baseline
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_catalog_binding"
down_revision: str | None = "0001_gateway_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateway_launches", sa.Column("catalog_digest", sa.String(64)))


def downgrade() -> None:
    op.drop_column("gateway_launches", "catalog_digest")
