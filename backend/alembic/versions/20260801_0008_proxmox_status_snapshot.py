"""Add the read-only Proxmox status observation cache.

Revision ID: 20260801_0008
Revises: 20260801_0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision: str = "20260801_0008"
down_revision: str | None = "20260801_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _enum() -> sa.Enum:
    return sa.Enum(
        "RUNNING",
        "STOPPED",
        "PAUSED",
        "UNKNOWN",
        "ERROR",
        name="proxmox_status",
        native_enum=True,
        create_constraint=True,
    )


def upgrade() -> None:
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_status", _enum(), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_status_reason", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_observed_name", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_uptime_seconds", sa.Integer(), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_cpu_usage", sa.Float(), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_memory_used_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_memory_max_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_last_synced_at", _datetime(), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_last_error_at", _datetime(), nullable=True),
    )
    op.add_column(
        "workspace_instances",
        sa.Column("proxmox_last_error_code", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_workspace_instances_proxmox_status",
        "workspace_instances",
        ["proxmox_status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_workspace_instances_proxmox_status", table_name="workspace_instances")
    for column in (
        "proxmox_last_error_code",
        "proxmox_last_error_at",
        "proxmox_last_synced_at",
        "proxmox_memory_max_bytes",
        "proxmox_memory_used_bytes",
        "proxmox_cpu_usage",
        "proxmox_uptime_seconds",
        "proxmox_observed_name",
        "proxmox_status_reason",
        "proxmox_status",
    ):
        op.drop_column("workspace_instances", column)
