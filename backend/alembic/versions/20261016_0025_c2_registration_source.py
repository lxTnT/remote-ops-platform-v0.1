"""C2 registration provenance, preserving legacy NULL rows.

Revision ID: 20261016_0025
Revises: 20261003_0024
"""
from alembic import op
import sqlalchemy as sa

revision = "20261016_0025"
down_revision = "20261003_0024"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workspace_instances", sa.Column("registration_source_marker", sa.String(36), nullable=True))


def downgrade():
    # A provenance column may gate access to newly registered resources.
    # Removing it would silently convert them into legacy instances.
    raise RuntimeError("C2_PROVENANCE_DOWNGRADE_REQUIRES_EXPLICIT_RECOVERY")
