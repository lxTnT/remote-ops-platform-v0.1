"""Add local authentication identities and credential state.

Revision ID: 20260801_0010
Revises: 20260801_0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260801_0010"
down_revision: str | None = "20260801_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _current_timestamp_default() -> sa.TextClause:
    dialect_name = op.get_bind().dialect.name
    expression = "CURRENT_TIMESTAMP(6)" if dialect_name == "mysql" else "CURRENT_TIMESTAMP"
    return sa.text(expression)


def _common_table_options() -> dict[str, str]:
    return {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}


def upgrade() -> None:
    # Local users do not have a Feishu identifier. Keep the legacy column and
    # unique index for backwards compatibility, but allow NULL values.
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("users", recreate="always") as batch:
            batch.alter_column(
                "feishu_user_id",
                existing_type=sa.String(length=128),
                nullable=True,
            )
    else:
        op.alter_column(
            "users",
            "feishu_user_id",
            existing_type=sa.String(length=128),
            nullable=True,
        )

    op.create_table(
        "user_identities",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("user_id", UUIDBinary(), nullable=False),
        sa.Column(
            "provider",
            sa.Enum(
                "LOCAL",
                "FEISHU",
                "LDAP",
                name="user_identity_provider",
                native_enum=True,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_user_identities_user", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_identities"),
        sa.UniqueConstraint("provider", "external_id", name="uq_user_identities_provider_external"),
        sa.UniqueConstraint("user_id", "provider", name="uq_user_identities_user_provider"),
        **_common_table_options(),
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"], unique=False)

    op.create_table(
        "local_credentials",
        sa.Column("user_id", UUIDBinary(), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("password_hash", sa.String(length=512), nullable=False),
        sa.Column(
            "password_must_change", sa.Boolean(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("failed_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", _datetime(), nullable=True),
        sa.Column("last_password_changed_at", _datetime(), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_local_credentials_user", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name="pk_local_credentials"),
        sa.UniqueConstraint("username", name="uq_local_credentials_username"),
        **_common_table_options(),
    )
    op.create_index(
        "ix_local_credentials_locked_until", "local_credentials", ["locked_until"], unique=False
    )

    op.add_column(
        "auth_sessions",
        sa.Column(
            "provider",
            sa.Enum(
                "LOCAL",
                "FEISHU",
                "LDAP",
                name="auth_session_provider",
                native_enum=True,
                create_constraint=True,
            ),
            server_default="FEISHU",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("auth_sessions", "provider")
    op.drop_table("local_credentials")
    op.drop_table("user_identities")
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("users", recreate="always") as batch:
            batch.alter_column(
                "feishu_user_id",
                existing_type=sa.String(length=128),
                nullable=False,
            )
    else:
        op.alter_column(
            "users",
            "feishu_user_id",
            existing_type=sa.String(length=128),
            nullable=False,
        )
