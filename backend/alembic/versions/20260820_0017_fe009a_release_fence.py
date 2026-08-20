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


_CURRENT_RELEASE_REASONS = ("LEASE_RELEASED", "FORCE_RELEASED", "LEASE_EXPIRED")


def _column_names(bind: sa.Connection, table_name: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table_name)}


def _index_names(bind: sa.Connection, table_name: str) -> set[str]:
    return {index["name"] for index in sa.inspect(bind).get_indexes(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    lease_columns = _column_names(bind, "workspace_leases")
    outbox_columns = _column_names(bind, "guacamole_revoke_outbox")
    if "release_generation" not in lease_columns:
        op.add_column(
            "workspace_leases", sa.Column("release_generation", sa.Integer(), nullable=True)
        )
    if "required_for_release" not in outbox_columns:
        op.add_column(
            "guacamole_revoke_outbox",
            sa.Column(
                "required_for_release", sa.Boolean(), nullable=False, server_default=sa.text("0")
            ),
        )
    if "release_generation" not in outbox_columns:
        op.add_column(
            "guacamole_revoke_outbox",
            sa.Column("release_generation", sa.Integer(), nullable=True),
        )
    if "rearm_count" not in outbox_columns:
        op.add_column(
            "guacamole_revoke_outbox",
            sa.Column("rearm_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
    if "ix_guacamole_revoke_outbox_release_fence" not in _index_names(
        bind, "guacamole_revoke_outbox"
    ):
        op.create_index(
            "ix_guacamole_revoke_outbox_release_fence",
            "guacamole_revoke_outbox",
            ["lease_id", "required_for_release", "release_generation", "status"],
        )

    # A lease already waiting in RELEASING was created by the pre-fence code.
    # Record the active generation, but only fence rows whose reason proves
    # they were emitted by the current release transition.  Reconnect cleanup
    # and other housekeeping rows remain historical.  If no row is provable,
    # the service fails closed and requires an explicit, audited retry.
    current_reasons = ", ".join(f"'{reason}'" for reason in _CURRENT_RELEASE_REASONS)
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
                f"""
                UPDATE guacamole_revoke_outbox r
                INNER JOIN workspace_leases l ON l.id = r.lease_id
                SET r.required_for_release = 1,
                    r.release_generation = l.release_generation
                WHERE l.status = 'RELEASING'
                  AND l.release_generation IS NOT NULL
                  AND r.release_generation IS NULL
                  AND r.reason IN ({current_reasons})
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
                    "AND release_generation IS NULL "
                    "AND reason IN ('LEASE_RELEASED', 'FORCE_RELEASED', 'LEASE_EXPIRED')"
                ),
                {"generation": version, "id": lease_id},
            )


def downgrade() -> None:
    # ADR-0061 requires retention of release evidence during rollback.  The
    # Alembic revision may move back for compatibility, but schema/data are
    # intentionally preserved and a subsequent upgrade is idempotent.
    return
