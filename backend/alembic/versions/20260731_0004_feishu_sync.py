"""Add Feishu hospital synchronization run and error history."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260731_0004"
down_revision: str | None = "20260731_0003"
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


def _enum(*values: str, name: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=True, create_constraint=True)


def upgrade() -> None:
    op.create_table(
        "sync_runs",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("trigger", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            _enum(
                "RUNNING",
                "SUCCEEDED",
                "PARTIAL",
                "SOURCE_UNAVAILABLE",
                "FAILED",
                name="sync_run_status",
            ),
            nullable=False,
        ),
        sa.Column(
            "started_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column("finished_at", _datetime(), nullable=True),
        sa.Column("records_read", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("records_created", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("records_updated", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("records_deactivated", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("records_failed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_page_token", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_sync_runs"),
        **_common_table_options(),
    )
    op.create_index("ix_sync_runs_provider_started_at", "sync_runs", ["provider", "started_at"])
    op.create_index("ix_sync_runs_status", "sync_runs", ["status"])

    op.create_table(
        "sync_errors",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("sync_run_id", UUIDBinary(), nullable=False),
        sa.Column("feishu_record_id", sa.String(length=128), nullable=True),
        sa.Column("external_hospital_id", sa.String(length=128), nullable=True),
        sa.Column("field_name", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=False),
        sa.Column("message", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["sync_run_id"], ["sync_runs.id"], name="fk_sync_errors_sync_run", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_sync_errors"),
        **_common_table_options(),
    )
    op.create_index("ix_sync_errors_sync_run_id", "sync_errors", ["sync_run_id"])
    op.create_index("ix_sync_errors_created_at", "sync_errors", ["created_at"])


def downgrade() -> None:
    op.drop_table("sync_errors")
    op.drop_table("sync_runs")
