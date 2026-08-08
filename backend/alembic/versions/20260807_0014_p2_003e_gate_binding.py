"""Bind P2-003E gates and launches to exact controlled runtime facts.

Revision ID: 20260807_0014
Revises: 20260807_0013
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20260807_0014"
down_revision: str | None = "20260807_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A readiness witness is intentionally short-lived.  Existing witnesses
    # were created without enforceable runtime bindings and must never survive
    # this migration.
    op.execute(sa.text("DELETE FROM p2_003e_readiness_gates"))
    op.add_column(
        "p2_003e_readiness_gates",
        sa.Column("guacamole_connection_id", sa.String(255), nullable=False),
    )
    op.add_column(
        "p2_003e_readiness_gates",
        sa.Column("proxmox_node", sa.String(128), nullable=False),
    )
    op.add_column(
        "p2_003e_readiness_gates",
        sa.Column("proxmox_vm_id", sa.Integer(), nullable=False),
    )
    op.add_column(
        "p2_003e_readiness_gates", sa.Column("vm_ip", sa.String(45), nullable=False)
    )
    op.add_column(
        "p2_003e_readiness_gates",
        sa.Column("operator_username", sa.String(128), nullable=False),
    )
    op.add_column(
        "guacamole_launch_intents", sa.Column("catalog_digest", sa.String(64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("guacamole_launch_intents", "catalog_digest")
    for name in (
        "operator_username",
        "vm_ip",
        "proxmox_vm_id",
        "proxmox_node",
        "guacamole_connection_id",
    ):
        op.drop_column("p2_003e_readiness_gates", name)
