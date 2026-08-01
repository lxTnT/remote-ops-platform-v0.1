"""Normalize the Phase-2 lease status contract.

Revision ID: 20260801_0005
Revises: 20260731_0004
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20260801_0005"
down_revision: str | None = "20260731_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = ("ACTIVE", "DISCONNECTED", "RELEASING", "RELEASED", "EXPIRED", "FORCE_RELEASED")
_NEW = ("LEASED", "IN_USE", "DISCONNECTED", "RELEASING", "RELEASED", "EXPIRED", "FORCE_RELEASED")


def _enum(values: tuple[str, ...]) -> sa.Enum:
    return sa.Enum(*values, name="workspace_lease_status", native_enum=True, create_constraint=True)


def _alter(values: tuple[str, ...]) -> None:
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        rendered = ", ".join(f"'{value}'" for value in values)
        op.execute(
            sa.text(f"ALTER TABLE workspace_leases MODIFY COLUMN status ENUM({rendered}) NOT NULL")
        )
        return

    # SQLite needs a table rebuild for a CHECK-backed Enum.  Alembic's batch
    # mode preserves all existing rows while replacing the generated check.
    with op.batch_alter_table("workspace_leases", recreate="always") as batch:
        batch.alter_column("status", existing_type=_enum(_OLD), type_=_enum(values), nullable=False)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        # The old SQLite CHECK rejects the new spelling, so rebuild first with
        # a temporary-compatible value in the copy operation below.
        with op.batch_alter_table("workspace_leases", recreate="always") as batch:
            batch.alter_column(
                "status", existing_type=_enum(_OLD), type_=sa.String(32), nullable=False
            )
        op.execute(sa.text("UPDATE workspace_leases SET status = 'LEASED' WHERE status = 'ACTIVE'"))
        with op.batch_alter_table("workspace_leases", recreate="always") as batch:
            batch.alter_column(
                "status", existing_type=sa.String(32), type_=_enum(_NEW), nullable=False
            )
        return

    _alter(
        (
            "ACTIVE",
            "LEASED",
            "IN_USE",
            "DISCONNECTED",
            "RELEASING",
            "RELEASED",
            "EXPIRED",
            "FORCE_RELEASED",
        )
    )
    op.execute(sa.text("UPDATE workspace_leases SET status = 'LEASED' WHERE status = 'ACTIVE'"))
    _alter(_NEW)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        with op.batch_alter_table("workspace_leases", recreate="always") as batch:
            batch.alter_column(
                "status", existing_type=_enum(_NEW), type_=sa.String(32), nullable=False
            )
        op.execute(
            sa.text(
                "UPDATE workspace_leases SET status = 'ACTIVE' WHERE status IN ('LEASED', 'IN_USE')"
            )
        )
        with op.batch_alter_table("workspace_leases", recreate="always") as batch:
            batch.alter_column(
                "status", existing_type=sa.String(32), type_=_enum(_OLD), nullable=False
            )
        return

    _alter(
        (
            "ACTIVE",
            "LEASED",
            "IN_USE",
            "DISCONNECTED",
            "RELEASING",
            "RELEASED",
            "EXPIRED",
            "FORCE_RELEASED",
        )
    )
    op.execute(
        sa.text(
            "UPDATE workspace_leases SET status = 'ACTIVE' WHERE status IN ('LEASED', 'IN_USE')"
        )
    )
    _alter(_OLD)
