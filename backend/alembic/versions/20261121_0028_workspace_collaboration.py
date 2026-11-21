"""Add FE-010 authorization and closure storage without rewriting existing data."""

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

from alembic import op
from app.db.types import UUIDBinary

revision = "20261121_0028"
down_revision = "20261029_0027"
branch_labels = depends_on = None


def _tables(mysql_clock: bool) -> tuple[sa.Table, ...]:
    metadata = sa.MetaData()
    options = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}
    clock = sa.text("CURRENT_TIMESTAMP(6)" if mysql_clock else "CURRENT_TIMESTAMP")

    def uid(name: str, *, optional: bool = False, primary: bool = False) -> sa.Column:
        return sa.Column(name, UUIDBinary(), nullable=optional, primary_key=primary)

    def timestamp(name: str, *, optional: bool = False, default: bool = False) -> sa.Column:
        return sa.Column(
            name,
            DATETIME(fsp=6),
            nullable=optional,
            server_default=clock if default else None,
        )

    return (
        sa.Table(
            "collaboration_pairing_codes",
            metadata,
            uid("id", primary=True),
            sa.Column("digest", sa.CHAR(64), nullable=False),
            uid("user_id"),
            uid("auth_session_id"),
            timestamp("expires_at"),
            timestamp("consumed_at", optional=True),
            sa.UniqueConstraint("digest", name="uq_collaboration_pairing_digest"),
            sa.Index("ix_collaboration_pairing_expiration", "auth_session_id", "expires_at"),
            **options,
        ),
        sa.Table(
            "collaboration_recipient_confirmations",
            metadata,
            uid("id", primary=True),
            uid("lease_id"),
            uid("owner_auth_session_id"),
            uid("remote_session_id"),
            uid("pairing_code_id"),
            timestamp("expires_at"),
            sa.UniqueConstraint(
                "lease_id",
                "owner_auth_session_id",
                "pairing_code_id",
                name="uq_collaboration_recipient_binding",
            ),
            **options,
        ),
        sa.Table(
            "workspace_collaborations",
            metadata,
            uid("id", primary=True),
            uid("lease_id"),
            uid("instance_id"),
            uid("remote_session_id"),
            uid("active_parent_id", optional=True),
            sa.Column("launch_reference", sa.String(255), nullable=False),
            sa.Column("original_tunnel_id", sa.String(255), nullable=False),
            uid("owner_user_id"),
            uid("owner_auth_session_id"),
            uid("guest_user_id"),
            uid("guest_auth_session_id", optional=True),
            timestamp("guest_left_at", optional=True),
            sa.Column("state", sa.String(16), nullable=False),
            timestamp("invitation_expires_at"),
            sa.Column("epoch", sa.Integer(), nullable=False),
            sa.Column("gateway_revision", sa.Integer(), nullable=False),
            sa.Column("writer", sa.String(5)),
            uid("last_operation_id", optional=True),
            timestamp("activated_at", optional=True),
            uid("stop_generation", optional=True),
            uid("stop_operation_id", optional=True),
            uid("close_witness_id", optional=True),
            uid("close_runtime_generation", optional=True),
            sa.Column("release_after_close", sa.Boolean(), nullable=False),
            timestamp("created_at", default=True),
            timestamp("updated_at", default=True),
            sa.UniqueConstraint("active_parent_id", name="uq_collaboration_active_parent"),
            sa.Index("ix_collaboration_lease_state", "lease_id", "state"),
            sa.Index("ix_collaboration_owner_state", "owner_user_id", "state"),
            sa.Index("ix_collaboration_guest_state", "guest_user_id", "state"),
            sa.CheckConstraint(
                "owner_user_id <> guest_user_id", name="ck_collaboration_distinct_users"
            ),
            sa.CheckConstraint("epoch >= 0", name="ck_collaboration_epoch"),
            **options,
        ),
        sa.Table(
            "collaboration_operations",
            metadata,
            uid("id", primary=True),
            uid("collaboration_id"),
            uid("auth_session_id"),
            sa.Column("key_digest", sa.CHAR(64), nullable=False),
            sa.Column("fingerprint", sa.CHAR(64), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            timestamp("created_at"),
            sa.UniqueConstraint(
                "auth_session_id",
                "key_digest",
                name="uq_collaboration_operation_key",
            ),
            sa.Index("ix_collaboration_operation_scope", "collaboration_id"),
            **options,
        ),
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name, column_name in (
        ("workspace_instances", "collaboration_enabled"),
        ("guacamole_launch_intents", "collaboration_tracking"),
    ):
        columns = {column["name"]: column for column in inspector.get_columns(table_name)}
        setting = columns.get(column_name)
        if setting is None:
            op.add_column(
                table_name,
                sa.Column(column_name, sa.Boolean(), nullable=False, server_default="0"),
            )
        elif setting["nullable"] or str(setting["default"]).strip("'\"()") != "0":
            raise RuntimeError("existing collaboration opt-in column differs from expected schema")

    for table in _tables(bind.dialect.name == "mysql"):
        if inspector.has_table(table.name):
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            uniques = {item["name"] for item in inspector.get_unique_constraints(table.name)}
            expected_uniques = {
                item.name for item in table.constraints if isinstance(item, sa.UniqueConstraint)
            }
            if not set(table.columns.keys()).issubset(existing) or not expected_uniques <= uniques:
                raise RuntimeError("existing FE-010 table differs from expected schema")
        else:
            table.create(bind)


def downgrade() -> None:
    raise RuntimeError("retain collaboration audit data and drain connections before code rollback")
