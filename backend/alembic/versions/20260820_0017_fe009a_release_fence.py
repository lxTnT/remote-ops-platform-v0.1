"""Add FE-009A release-generation fencing for revoke outbox rows.

Revision ID: 20260820_0017
Revises: 20260814_0016
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20260820_0017"
down_revision: str | None = "20260814_0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("workspace_leases", sa.Column("release_generation", sa.Integer(), nullable=True))
    op.add_column(
        "guacamole_revoke_outbox",
        sa.Column(
            "required_for_release", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
    )
    op.add_column(
        "guacamole_revoke_outbox",
        sa.Column("release_generation", sa.Integer(), nullable=True),
    )
    op.add_column(
        "guacamole_revoke_outbox",
        sa.Column("rearm_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.create_index(
        "ix_guacamole_revoke_outbox_release_fence",
        "guacamole_revoke_outbox",
        ["lease_id", "required_for_release", "release_generation", "status"],
    )

    # A lease already waiting in RELEASING was created by the pre-fence code.
    # Preserve its old safety behavior by treating its existing rows as the
    # required set for its current version.  Other historical rows remain
    # housekeeping and do not become release blockers.
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        bind.execute(
            sa.text(
                """
                UPDATE workspace_leases
                SET release_generation = version
                WHERE status = 'RELEASING' AND release_generation IS NULL
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE guacamole_revoke_outbox r
                INNER JOIN workspace_leases l ON l.id = r.lease_id
                SET r.required_for_release = 1,
                    r.release_generation = l.release_generation
                WHERE l.status = 'RELEASING'
                  AND l.release_generation IS NOT NULL
                  AND r.release_generation IS NULL
                """
            )
        )
    else:
        # SQLite is used by the deterministic local seam tests.  Keep this
        # equivalent to the MySQL backfill without relying on UPDATE JOIN.
        rows = bind.execute(
            sa.text(
                "SELECT id, version FROM workspace_leases "
                "WHERE status = 'RELEASING' AND release_generation IS NULL"
            )
        ).all()
        for lease_id, version in rows:
            bind.execute(
                sa.text(
                    "UPDATE workspace_leases SET release_generation = :generation WHERE id = :id"
                ),
                {"generation": version, "id": lease_id},
            )
            bind.execute(
                sa.text(
                    "UPDATE guacamole_revoke_outbox SET required_for_release = 1, "
                    "release_generation = :generation WHERE lease_id = :id "
                    "AND release_generation IS NULL"
                ),
                {"generation": version, "id": lease_id},
            )


def downgrade() -> None:
    op.drop_index(
        "ix_guacamole_revoke_outbox_release_fence", table_name="guacamole_revoke_outbox"
    )
    op.drop_column("guacamole_revoke_outbox", "rearm_count")
    op.drop_column("guacamole_revoke_outbox", "release_generation")
    op.drop_column("guacamole_revoke_outbox", "required_for_release")
    op.drop_column("workspace_leases", "release_generation")
