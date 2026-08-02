"""Create durable Gateway state tables.

Revision ID: 0001_gateway_baseline
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import BINARY, DATETIME

from alembic import op

revision: str = "0001_gateway_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _uuid() -> sa.types.TypeEngine[object]:
    return BINARY(16)


def _dt() -> sa.types.TypeEngine[object]:
    return DATETIME(fsp=6)


def upgrade() -> None:
    options = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}
    op.create_table(
        "gateway_launches",
        sa.Column("launch_reference", sa.String(255), primary_key=True),
        sa.Column("lease_id", _uuid(), nullable=False),
        sa.Column("connection_id", sa.String(255), nullable=False),
        sa.Column("expires_at", _dt(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("created_at", _dt(), nullable=False),
        **options,
    )
    op.create_index("ix_gateway_launches_lease_id", "gateway_launches", ["lease_id"])
    op.create_table(
        "gateway_browser_sessions",
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column("lease_id", _uuid(), nullable=False),
        sa.Column("launch_reference", sa.String(255), nullable=False),
        sa.Column("session_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", _dt(), nullable=False),
        sa.Column("handoff_location", sa.String(1024)),
        sa.Column("active", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", _dt(), nullable=False),
        **options,
    )
    op.create_index(
        "ix_gateway_browser_sessions_launch", "gateway_browser_sessions", ["launch_reference"]
    )
    op.create_table(
        "gateway_browser_tickets",
        sa.Column("ticket_digest", sa.String(64), primary_key=True),
        sa.Column("id", _uuid(), nullable=False, unique=True),
        sa.Column("session_id", _uuid(), nullable=False),
        sa.Column("launch_reference", sa.String(255), nullable=False),
        sa.Column("attempt_id", _uuid(), nullable=False),
        sa.Column("operation", sa.String(20), nullable=False),
        sa.Column("authorization_id", _uuid()),
        sa.Column("expires_at", _dt(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("handoff_location", sa.String(1024)),
        sa.Column("handoff_claim_expires_at", _dt()),
        sa.UniqueConstraint("attempt_id", "operation", name="uq_gateway_ticket_attempt"),
        **options,
    )
    op.create_table(
        "gateway_claims",
        sa.Column("authorization_id", _uuid(), primary_key=True),
        sa.Column("lease_id", _uuid(), nullable=False),
        sa.Column("launch_reference", sa.String(255), nullable=False),
        sa.Column("attempt_id", _uuid(), nullable=False),
        sa.Column("operation", sa.String(20), nullable=False),
        sa.Column("expires_at", _dt(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("browser_session_digest", sa.String(64)),
        sa.UniqueConstraint(
            "launch_reference", "attempt_id", "operation", name="uq_gateway_claim_attempt"
        ),
        **options,
    )
    op.create_table(
        "gateway_event_outbox",
        sa.Column("event_id", _uuid(), primary_key=True),
        sa.Column("event_key", sa.String(768), nullable=False, unique=True),
        sa.Column("event_type", sa.String(16), nullable=False),
        sa.Column("lease_id", _uuid(), nullable=False),
        sa.Column("launch_reference", sa.String(255), nullable=False),
        sa.Column("guacamole_session_id", sa.String(255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("body_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", _dt(), nullable=False),
        sa.Column("lease_owner", sa.String(128)),
        sa.Column("lease_expires_at", _dt()),
        sa.Column("last_error_class", sa.String(64)),
        sa.Column("created_at", _dt(), nullable=False),
        sa.Column("delivered_at", _dt()),
        sa.Column("predecessor_key", sa.String(768)),
        **options,
    )
    op.create_index(
        "ix_gateway_event_outbox_ready", "gateway_event_outbox", ["status", "next_attempt_at"]
    )
    op.create_index(
        "ix_gateway_event_outbox_predecessor", "gateway_event_outbox", ["predecessor_key"]
    )


def downgrade() -> None:
    for table in (
        "gateway_event_outbox",
        "gateway_claims",
        "gateway_browser_tickets",
        "gateway_browser_sessions",
        "gateway_launches",
    ):
        op.drop_table(table)
