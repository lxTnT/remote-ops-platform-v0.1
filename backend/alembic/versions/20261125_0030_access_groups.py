"""Store access groups and the explicit hospital grant configuration."""

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

from alembic import op
from app.db.types import UUIDBinary

revision = "20261125_0030"
down_revision = "20261124_0029"
branch_labels = depends_on = None


def _timestamp_default() -> sa.TextClause:
    name = op.get_context().dialect.name
    return sa.text("CURRENT_TIMESTAMP(6)" if name == "mysql" else "CURRENT_TIMESTAMP")


def upgrade() -> None:
    timestamp = _timestamp_default()
    op.create_table(
        "access_groups",
        sa.Column("id", UUIDBinary(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("name_key", sa.String(64), nullable=False),
        sa.Column("description", sa.String(500)),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", DATETIME(fsp=6), nullable=False, server_default=timestamp),
        sa.Column("updated_at", DATETIME(fsp=6), nullable=False, server_default=timestamp),
        sa.UniqueConstraint("name_key", name="uq_access_groups_name_key"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_table(
        "access_group_memberships",
        sa.Column("group_id", UUIDBinary(), primary_key=True),
        sa.Column("user_id", UUIDBinary(), primary_key=True),
        sa.Column("created_at", DATETIME(fsp=6), nullable=False, server_default=timestamp),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["access_groups.id"],
            name="fk_access_group_memberships_group",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_access_group_memberships_user",
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_access_group_memberships_user_group",
        "access_group_memberships",
        ["user_id", "group_id"],
    )
    op.create_table(
        "hospital_access_grants",
        sa.Column("id", UUIDBinary(), primary_key=True),
        sa.Column("hospital_id", UUIDBinary(), nullable=False),
        sa.Column("user_id", UUIDBinary()),
        sa.Column("group_id", UUIDBinary()),
        sa.Column("starts_at", DATETIME(fsp=6)),
        sa.Column("expires_at", DATETIME(fsp=6)),
        sa.Column("created_at", DATETIME(fsp=6), nullable=False, server_default=timestamp),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name="fk_hospital_access_grants_hospital",
            ondelete="RESTRICT",
        ),
        # The implicit action is restrictive and supports the principal CHECK
        # in MySQL, which disallows explicit actions on CHECK columns.
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_hospital_access_grants_user"),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["access_groups.id"],
            name="fk_hospital_access_grants_group",
        ),
        sa.CheckConstraint(
            "(user_id IS NOT NULL AND group_id IS NULL) "
            "OR (user_id IS NULL AND group_id IS NOT NULL)",
            name="ck_hospital_access_grants_principal",
        ),
        sa.CheckConstraint(
            "starts_at IS NULL OR expires_at IS NULL OR starts_at < expires_at",
            name="ck_hospital_access_grants_window",
        ),
        sa.UniqueConstraint(
            "user_id", "hospital_id", name="uq_hospital_access_grants_user_hospital"
        ),
        sa.UniqueConstraint(
            "group_id", "hospital_id", name="uq_hospital_access_grants_group_hospital"
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("ix_hospital_access_grants_hospital", "hospital_access_grants", ["hospital_id"])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Access group downgrade requires an online emptiness check")
    connection = op.get_bind()
    for table in ("hospital_access_grants", "access_group_memberships", "access_groups"):
        if connection.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1")):
            raise RuntimeError("Access group configuration requires a forward-compatible release")
    op.drop_table("hospital_access_grants")
    op.drop_table("access_group_memberships")
    op.drop_table("access_groups")
