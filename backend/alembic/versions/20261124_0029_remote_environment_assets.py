"""Persist per-environment asset lists, preserving existing assignments."""

import sqlalchemy as sa

from alembic import op
from app.db.types import UUIDBinary

revision = "20261124_0029"
down_revision = "20261121_0028"
branch_labels = depends_on = None


def upgrade() -> None:
    op.add_column(
        "remote_environments",
        sa.Column("asset_list_enabled", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.create_table(
        "remote_environment_assets",
        sa.Column("remote_environment_id", UUIDBinary(), nullable=False, primary_key=True),
        sa.Column("workspace_instance_id", UUIDBinary(), nullable=False, primary_key=True),
        sa.ForeignKeyConstraint(
            ["remote_environment_id"],
            ["remote_environments.id"],
            name="fk_remote_environment_assets_env",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_instance_id"],
            ["workspace_instances.id"],
            name="fk_remote_environment_assets_instance",
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_remote_environment_assets_instance",
        "remote_environment_assets",
        ["workspace_instance_id"],
    )
    # The SQL copies the UUID bytes without materializing UUIDs or modifying
    # legacy links. Empty environments get the same explicit mode as others.
    op.execute(
        "INSERT INTO remote_environment_assets (remote_environment_id, workspace_instance_id) "
        "SELECT e.id, w.id FROM remote_environments e JOIN workspace_instances w ON "
        "e.workspace_policy = 'DEDICATED' AND w.dedicated_environment_id = e.id "
        "UNION ALL "
        "SELECT e.id, w.id FROM remote_environments e JOIN workspace_instances w ON "
        "e.workspace_policy = 'POOL' AND w.pool_id = e.workspace_pool_id"
    )
    op.execute("UPDATE remote_environments SET asset_list_enabled = 1")


def downgrade() -> None:
    # A changed explicit list cannot be projected faithfully into legacy pool
    # ownership. A downgrade is only lossless before any such configuration.
    unchanged = op.get_bind().scalar(
        sa.text(
            "SELECT CASE WHEN EXISTS ("
            " SELECT 1 FROM remote_environment_assets a JOIN remote_environments e "
            " ON e.id = a.remote_environment_id JOIN workspace_instances w "
            " ON w.id = a.workspace_instance_id WHERE e.asset_list_enabled <> 1 OR "
            " NOT COALESCE((e.workspace_policy = 'DEDICATED' "
            " AND w.dedicated_environment_id = e.id) OR "
            " (e.workspace_policy = 'POOL' AND w.pool_id = e.workspace_pool_id), 0)"
            ") OR EXISTS ("
            " SELECT 1 FROM remote_environments e JOIN workspace_instances w ON "
            " (e.workspace_policy = 'DEDICATED' AND w.dedicated_environment_id = e.id) OR "
            " (e.workspace_policy = 'POOL' AND w.pool_id = e.workspace_pool_id) "
            " WHERE e.asset_list_enabled = 1 AND NOT EXISTS ("
            " SELECT 1 FROM remote_environment_assets a WHERE a.remote_environment_id = e.id "
            " AND a.workspace_instance_id = w.id)"
            ") THEN 0 ELSE 1 END"
        )
    )
    if unchanged != 1:
        raise RuntimeError("Changed hospital asset lists require a forward-compatible release")
    # Drop the table and its indexes together: InnoDB requires the reverse
    # index while the asset foreign key still exists.
    op.drop_table("remote_environment_assets")
    op.drop_column("remote_environments", "asset_list_enabled")
