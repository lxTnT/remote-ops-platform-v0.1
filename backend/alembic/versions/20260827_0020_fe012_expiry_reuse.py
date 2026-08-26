"""Persist the lease binding identity used by FE-012 safe reuse.

Revision ID: 20260827_0020
Revises: 20260820_0019
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20260827_0020"
down_revision: str | None = "20260820_0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("workspace_leases")}
    if "release_binding_fingerprint" not in columns:
        op.add_column(
            "workspace_leases",
            sa.Column("release_binding_fingerprint", sa.String(length=64), nullable=True),
        )


def downgrade() -> None:
    # The fingerprint is safety evidence for release/reuse decisions.  Keep it
    # across compatibility rollback so an old binary cannot silently discard
    # the identity that fenced a release.
    return
