"""Formalize lease-scoped file-transfer policy and audit state.

Revision ID: 20260901_0021
Revises: 20260827_0020

This is one additive revision.  Existing environments and leases are kept
dark (both directions disabled); the application enables upload by default
only for newly-created environments.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260901_0021"
down_revision: str | None = "20260827_0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _now_default() -> sa.TextClause:
    return sa.text(
        "CURRENT_TIMESTAMP(6)" if op.get_bind().dialect.name == "mysql" else "CURRENT_TIMESTAMP"
    )


def _add_column_if_missing(table: str, column: sa.Column[object]) -> None:
    names = {item["name"] for item in sa.inspect(op.get_bind()).get_columns(table)}
    if column.name not in names:
        op.add_column(table, column)


def _create_tables() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("file_transfer_settings"):
        op.create_table(
            "file_transfer_settings",
            sa.Column("id", sa.String(length=16), nullable=False),
            sa.Column("kill_switch_enabled", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("state_version", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("updated_by", UUIDBinary(), nullable=True),
            sa.Column("updated_at", _datetime(), nullable=False, server_default=_now_default()),
            sa.ForeignKeyConstraint(
                ["updated_by"], ["users.id"], name="fk_file_transfer_settings_updated_by"
            ),
            sa.PrimaryKeyConstraint("id", name="pk_file_transfer_settings"),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )
    else:
        _add_column_if_missing(
            "file_transfer_settings",
            sa.Column("state_version", sa.BigInteger(), nullable=False, server_default="0"),
        )
    if not inspector.has_table("file_transfer_records"):
        op.create_table(
            "file_transfer_records",
            sa.Column("id", UUIDBinary(), nullable=False),
            sa.Column("transfer_id", sa.String(length=255), nullable=False),
            sa.Column("lease_id", UUIDBinary(), nullable=False),
            sa.Column("operator_id", UUIDBinary(), nullable=False),
            sa.Column("direction", sa.String(length=8), nullable=False),
            sa.Column("status", sa.String(length=9), nullable=False),
            sa.Column("extension", sa.String(length=128), nullable=False),
            sa.Column("file_name_digest", sa.String(length=64), nullable=False),
            sa.Column("byte_count", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("reason_code", sa.String(length=64), nullable=False),
            sa.Column("started_at", _datetime(), nullable=False, server_default=_now_default()),
            sa.Column("finished_at", _datetime(), nullable=True),
            sa.CheckConstraint("byte_count >= 0", name="ck_file_transfer_records_byte_count"),
            sa.CheckConstraint(
                "direction IN ('UPLOAD', 'DOWNLOAD')",
                name="ck_file_transfer_records_direction",
            ),
            sa.CheckConstraint(
                "status IN ('STARTED', 'COMPLETED', 'FAILED', 'CANCELLED')",
                name="ck_file_transfer_records_status",
            ),
            sa.ForeignKeyConstraint(
                ["lease_id"], ["workspace_leases.id"],
                name="fk_file_transfer_records_lease", ondelete="RESTRICT",
            ),
            sa.ForeignKeyConstraint(
                ["operator_id"], ["users.id"],
                name="fk_file_transfer_records_operator", ondelete="RESTRICT",
            ),
            sa.PrimaryKeyConstraint("id", name="pk_file_transfer_records"),
            sa.UniqueConstraint("transfer_id", name="uq_file_transfer_records_transfer_id"),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )
    if not inspector.has_table("file_transfer_outbox"):
        op.create_table(
            "file_transfer_outbox",
            sa.Column("id", UUIDBinary(), nullable=False),
            sa.Column("transfer_id", UUIDBinary(), nullable=False),
            sa.Column("event_kind", sa.String(length=16), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "next_attempt_at", _datetime(), nullable=False, server_default=_now_default()
            ),
            sa.Column("delivered_at", _datetime(), nullable=True),
            sa.Column("last_error_code", sa.String(length=64), nullable=True),
            sa.Column("lease_owner", sa.String(length=64), nullable=True),
            sa.Column("lease_expires_at", _datetime(), nullable=True),
            sa.CheckConstraint(
                "event_kind IN ('START', 'COMPLETED', 'FAILED', 'CANCELLED')",
                name="ck_file_transfer_outbox_event_kind",
            ),
            sa.CheckConstraint(
                "status IN ('READY', 'IN_FLIGHT', 'DELIVERED', 'RETRYABLE', 'DEAD_LETTER')",
                name="ck_file_transfer_outbox_status",
            ),
            sa.ForeignKeyConstraint(
                ["transfer_id"], ["file_transfer_records.id"],
                name="fk_file_transfer_outbox_transfer", ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name="pk_file_transfer_outbox"),
            sa.UniqueConstraint("transfer_id", "event_kind", name="uq_file_transfer_outbox_event"),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )

    for table, name, columns in (
        (
            "file_transfer_records",
            "ix_file_transfer_records_lease_direction_status",
            ["lease_id", "direction", "status"],
        ),
        ("file_transfer_records", "ix_file_transfer_records_started_at", ["started_at"]),
        (
            "file_transfer_outbox",
            "ix_file_transfer_outbox_status_next",
            ["status", "next_attempt_at"],
        ),
    ):
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes(table)}
        if name not in indexes:
            op.create_index(name, table, columns)


def upgrade() -> None:
    # Keep all pre-existing resources dark.  The model's Python/server default
    # for a newly-created environment is upload=true, while this migration's
    # explicit UPDATE provides the compatibility backfill.
    _add_column_if_missing(
        "remote_environments",
        sa.Column("file_upload_enabled", sa.Boolean(), nullable=False, server_default="1"),
    )
    _add_column_if_missing(
        "remote_environments",
        sa.Column("file_download_enabled", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.execute(
        sa.text(
            "UPDATE remote_environments "
            "SET file_upload_enabled = 0, file_download_enabled = 0"
        )
    )
    _add_column_if_missing(
        "workspace_leases",
        sa.Column("file_upload_enabled", sa.Boolean(), nullable=False, server_default="0"),
    )
    _add_column_if_missing(
        "workspace_leases",
        sa.Column("file_download_enabled", sa.Boolean(), nullable=False, server_default="0"),
    )
    _add_column_if_missing(
        "workspace_leases",
        sa.Column("transfer_directory_name", sa.String(length=64), nullable=True),
    )
    _create_tables()
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        bind.execute(
            sa.text(
                "INSERT IGNORE INTO file_transfer_settings "
                "(id, kill_switch_enabled, state_version) VALUES ('global', 0, 0)"
            )
        )
    else:
        bind.execute(
            sa.text(
                "INSERT OR IGNORE INTO file_transfer_settings "
                "(id, kill_switch_enabled, state_version) VALUES ('global', 0, 0)"
            )
        )


def downgrade() -> None:
    # Compatibility rollback must not discard transfer audit, lease snapshots,
    # or kill-switch state.  Older binaries ignore these additive columns and
    # keep file transfer disabled through their existing configuration.
    # This compatibility downgrade intentionally keeps the additive transfer
    # tables, audit/outbox rows and lease directory references.  Older
    # binaries do not understand the columns, so force both the global and
    # per-lease/environment admission flags closed before handing control
    # back.  No destructive DROP is allowed here.
    bind = op.get_bind()
    for table, columns in (
        ("remote_environments", ("file_upload_enabled", "file_download_enabled")),
        ("workspace_leases", ("file_upload_enabled", "file_download_enabled")),
    ):
        if sa.inspect(bind).has_table(table):
            existing = {item["name"] for item in sa.inspect(bind).get_columns(table)}
            present = [column for column in columns if column in existing]
            if present:
                bind.execute(
                    sa.text(
                        "UPDATE " + table + " SET " +
                        ", ".join(column + " = 0" for column in present)
                    )
                )
    if sa.inspect(bind).has_table("file_transfer_settings"):
        bind.execute(
            sa.text(
                "UPDATE file_transfer_settings SET kill_switch_enabled = 1"
            )
        )
