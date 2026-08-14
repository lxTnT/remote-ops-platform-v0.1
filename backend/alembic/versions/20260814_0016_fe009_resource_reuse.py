"""Add FE-009 pool defaults and reusable-member confirmation state.

Revision ID: 20260814_0016
Revises: 20260812_0015
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision: str = "20260814_0016"
down_revision: str | None = "20260812_0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _reuse_enum() -> sa.Enum:
    return sa.Enum(
        "READY",
        "CLEANUP_REQUIRED",
        "BLOCKED",
        name="workspace_reuse_status",
        native_enum=True,
        create_constraint=True,
    )


def upgrade() -> None:
    # Existing pools retain their explicit enabled value; only future inserts
    # default to disabled. This avoids silently stopping a currently approved
    # environment during an additive migration.
    if op.get_bind().dialect.name == "mysql":
        op.alter_column(
            "workspace_pools",
            "enabled",
            existing_type=sa.Boolean(),
            server_default=sa.text("0"),
            existing_nullable=False,
        )
    op.add_column(
        "workspace_instances",
        sa.Column(
            "reuse_status",
            _reuse_enum(),
            nullable=False,
            server_default="READY",
        ),
    )
    op.add_column("workspace_instances", sa.Column("reuse_verified_at", _datetime(), nullable=True))
    reuse_verified_by = sa.Column("reuse_verified_by", mysql.BINARY(16), nullable=True)
    if op.get_bind().dialect.name != "sqlite":
        reuse_verified_by.append_foreign_key(
            sa.ForeignKey("users.id", name="fk_workspace_instances_reuse_verified_by")
        )
    op.add_column("workspace_instances", reuse_verified_by)
    op.add_column(
        "workspace_instances",
        sa.Column("reuse_verification_key_hash", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_workspace_instances_reuse_status",
        "workspace_instances",
        ["reuse_status"],
    )


def downgrade() -> None:
    op.drop_index("ix_workspace_instances_reuse_status", table_name="workspace_instances")
    op.drop_column("workspace_instances", "reuse_verification_key_hash")
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint(
            "fk_workspace_instances_reuse_verified_by",
            "workspace_instances",
            type_="foreignkey",
        )
    op.drop_column("workspace_instances", "reuse_verified_by")
    op.drop_column("workspace_instances", "reuse_verified_at")
    op.drop_column("workspace_instances", "reuse_status")
    if op.get_bind().dialect.name == "mysql":
        op.alter_column(
            "workspace_pools",
            "enabled",
            existing_type=sa.Boolean(),
            server_default=sa.text("1"),
            existing_nullable=False,
        )
