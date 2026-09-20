"""Add the FE-012-21 v1 event receipt and release-fenced session identity."""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260913_0023"
down_revision: str | None = "20260912_0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _dt() -> sa.types.TypeEngine[Any]:
    return mysql.DATETIME(fsp=6)


def _current_timestamp_default(dialect_name: str | None = None) -> sa.TextClause:
    """Use a precision-matched default for ``DATETIME(6)`` columns."""

    if dialect_name is None:
        dialect_name = op.get_bind().dialect.name
    expression = "CURRENT_TIMESTAMP(6)" if dialect_name == "mysql" else "CURRENT_TIMESTAMP"
    return sa.text(expression)


def _add_column_if_missing(table: str, column: sa.Column[Any]) -> None:
    bind = op.get_bind()
    if column.name not in {item["name"] for item in sa.inspect(bind).get_columns(table)}:
        op.add_column(table, column)


def _ensure_index(table: str, name: str, columns: list[str], *, unique: bool = False) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {item["name"]: item for item in inspector.get_indexes(table)}
    current = indexes.get(name)
    if current is not None and (
        bool(current.get("unique")) != unique or list(current.get("column_names") or []) != columns
    ):
        op.drop_index(name, table_name=table)
        current = None
    if current is None:
        op.create_index(name, table, columns, unique=unique)


def _require_destructive_rollback_gate(bind: Any) -> None:
    """Require an independently recorded, empty-data host rollback window."""

    if os.environ.get("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE") != "FE012_21":
        raise RuntimeError("FE-012-21 destructive downgrade is blocked")
    if os.environ.get("FE012_21_ROLLBACK_MODE") != "HOST_ROLLBACK":
        raise RuntimeError("FE-012-21 downgrade requires HOST_ROLLBACK mode")
    proof_name = os.environ.get("FE012_21_BACKUP_PROOF_FILE")
    expected_sha = os.environ.get("FE012_21_BACKUP_PROOF_SHA256", "")
    if not proof_name or len(expected_sha) != 64:
        raise RuntimeError("FE-012-21 downgrade requires backup provenance")
    proof = Path(proof_name)
    if not proof.is_file():
        raise RuntimeError("FE-012-21 downgrade backup provenance is unavailable")
    actual_sha = hashlib.sha256(proof.read_bytes()).hexdigest()
    if not hmac.compare_digest(actual_sha, expected_sha.lower()):
        raise RuntimeError("FE-012-21 downgrade backup provenance does not match")
    content = proof.read_text(encoding="utf-8")
    if "FE012_21_BACKUP_PROOF_V1" not in content or "head=20260913_0023" not in content:
        raise RuntimeError("FE-012-21 downgrade backup provenance is invalid")
    receipt_count = int(
        bind.execute(sa.text("SELECT COUNT(*) FROM guacamole_event_receipts")).scalar_one()
    )
    identity_count = int(
        bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM remote_sessions WHERE "
                "connect_event_id IS NOT NULL OR disconnect_event_id IS NOT NULL OR "
                "connection_id IS NOT NULL OR launch_reference IS NOT NULL OR "
                "ticket_digest IS NOT NULL OR browser_session_digest IS NOT NULL OR "
                "release_generation IS NOT NULL OR release_binding_fingerprint IS NOT NULL"
            )
        ).scalar_one()
    )
    if receipt_count or identity_count:
        raise RuntimeError("FE-012-21 downgrade is blocked while event identity data exists")


def upgrade() -> None:
    for name, column in (
        ("connect_event_id", sa.Column("connect_event_id", UUIDBinary(), nullable=True)),
        ("disconnect_event_id", sa.Column("disconnect_event_id", UUIDBinary(), nullable=True)),
        ("connection_id", sa.Column("connection_id", sa.String(255), nullable=True)),
        ("launch_reference", sa.Column("launch_reference", sa.String(255), nullable=True)),
        ("ticket_digest", sa.Column("ticket_digest", sa.CHAR(64), nullable=True)),
        ("browser_session_digest", sa.Column("browser_session_digest", sa.CHAR(64), nullable=True)),
        ("release_generation", sa.Column("release_generation", sa.Integer(), nullable=True)),
        (
            "release_binding_fingerprint",
            sa.Column("release_binding_fingerprint", sa.CHAR(64), nullable=True),
        ),
    ):
        del name
        _add_column_if_missing("remote_sessions", column)
    _ensure_index(
        "remote_sessions", "uq_remote_sessions_connect_event_id", ["connect_event_id"], unique=True
    )
    _ensure_index(
        "remote_sessions",
        "uq_remote_sessions_disconnect_event_id",
        ["disconnect_event_id"],
        unique=True,
    )
    # Reconnect creates a fresh RemoteSession row for the same lease/launch;
    # this is a lookup index, not a uniqueness fence.
    _ensure_index(
        "remote_sessions",
        "ix_remote_sessions_remote_event_identity",
        ["lease_id", "launch_reference"],
    )

    bind = op.get_bind()
    if not sa.inspect(bind).has_table("guacamole_event_receipts"):
        op.create_table(
            "guacamole_event_receipts",
            sa.Column("event_id", UUIDBinary(), nullable=False),
            sa.Column("event_type", sa.String(16), nullable=False),
            sa.Column("lease_id", UUIDBinary(), nullable=False),
            sa.Column("connection_id", sa.String(255), nullable=False),
            sa.Column("launch_reference", sa.String(255), nullable=False),
            sa.Column("guacamole_session_id", sa.String(255), nullable=False),
            sa.Column("ticket_digest", sa.CHAR(64), nullable=False),
            sa.Column("browser_session_digest", sa.CHAR(64), nullable=False),
            sa.Column(
                "canonicalization_version", sa.String(8), nullable=False, server_default="v1"
            ),
            sa.Column("payload_sha256", sa.CHAR(64), nullable=False),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("result_http_status", sa.SmallInteger(), nullable=False),
            sa.Column("result_code", sa.String(64), nullable=False),
            sa.Column(
                "remote_session_id",
                UUIDBinary(),
                sa.ForeignKey(
                    "remote_sessions.id",
                    name="fk_guacamole_event_receipts_remote_session",
                ),
                nullable=True,
            ),
            sa.Column("accepted_release_generation", sa.Integer(), nullable=True),
            sa.Column("witness_recorded_at", _dt(), nullable=True),
            sa.Column(
                "created_at", _dt(), nullable=False, server_default=_current_timestamp_default()
            ),
            sa.Column("committed_at", _dt(), nullable=True),
            sa.CheckConstraint(
                "event_type IN ('CONNECT', 'DISCONNECT')",
                name="ck_guacamole_event_receipts_type",
            ),
            sa.CheckConstraint(
                "status IN ('COMMITTED', 'REJECTED_FINAL')",
                name="ck_guacamole_event_receipts_status",
            ),
            sa.ForeignKeyConstraint(
                ["lease_id"],
                ["workspace_leases.id"],
                name="fk_guacamole_event_receipts_lease",
                ondelete="RESTRICT",
            ),
            sa.PrimaryKeyConstraint("event_id", name="pk_guacamole_event_receipts"),
            sa.UniqueConstraint(
                "event_type",
                "lease_id",
                "launch_reference",
                "guacamole_session_id",
                name="uq_guacamole_event_receipts_semantic",
            ),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )
    inspector = sa.inspect(bind)
    indexes = {item["name"] for item in inspector.get_indexes("guacamole_event_receipts")}
    for name, columns in (
        ("ix_guacamole_event_receipts_remote_session", ["remote_session_id"]),
        (
            "ix_guacamole_event_receipts_terminal",
            ["event_type", "status", "committed_at"],
        ),
    ):
        if name not in indexes:
            op.create_index(name, "guacamole_event_receipts", columns)


def downgrade() -> None:
    _require_destructive_rollback_gate(op.get_bind())
    op.drop_table("guacamole_event_receipts")
    bind = op.get_bind()
    for name in (
        "uq_remote_sessions_connect_event_id",
        "uq_remote_sessions_disconnect_event_id",
        "ix_remote_sessions_remote_event_identity",
    ):
        if name in {item["name"] for item in sa.inspect(bind).get_indexes("remote_sessions")}:
            op.drop_index(name, table_name="remote_sessions")
    for name in (
        "release_binding_fingerprint",
        "release_generation",
        "connection_id",
        "browser_session_digest",
        "ticket_digest",
        "launch_reference",
        "disconnect_event_id",
        "connect_event_id",
    ):
        op.drop_column("remote_sessions", name)
