"""Persist exact FE-010 process generations, reservations and close evidence."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import BINARY, DATETIME

from alembic import op

revision: str = "0004_fe010_collaboration"
down_revision: str | None = "0003_fe01221_event_contract"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    options = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}
    op.add_column(
        "gateway_launches",
        sa.Column("collaboration_tracking", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.create_table(
        "gateway_collaborations",
        sa.Column("id", BINARY(16), primary_key=True),
        sa.Column("lease_id", BINARY(16), nullable=False),
        sa.Column("launch_reference", sa.String(255), nullable=False, unique=True),
        sa.Column("original_tunnel_id", BINARY(16), nullable=False, unique=True),
        sa.Column("runtime_id", BINARY(16)),
        sa.Column("anchor_id", BINARY(16)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("selected_writer", sa.String(8)),
        sa.Column("writer", sa.String(8)),
        sa.Column("guest_departed", sa.Integer(), nullable=False),
        sa.Column("command_id", BINARY(16)),
        sa.Column("command_kind", sa.String(16)),
        sa.Column("command_target", sa.String(8)),
        sa.Column("close_transport_ids", sa.Text(), nullable=False),
        sa.Column("stop_generation", BINARY(16)),
        sa.Column("desktop_retired", sa.Integer(), nullable=False),
        sa.Column("witness_id", BINARY(16)),
        sa.Column("witness_delivered", sa.Integer(), nullable=False),
        **options,
    )
    op.create_table(
        "gateway_collaboration_transports",
        sa.Column("id", BINARY(16), primary_key=True),
        sa.Column("launch_reference", sa.String(255), nullable=False),
        sa.Column("collaboration_id", BINARY(16)),
        sa.Column("runtime_id", BINARY(16)),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("actor", sa.String(8), nullable=False),
        sa.Column("writable", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("browser_session_digest", sa.String(64)),
        sa.Column("browser_ticket_digest", sa.String(64)),
        sa.Column("expires_at", DATETIME(fsp=6)),
        sa.Column("close_command_id", BINARY(16)),
        sa.Column("close_epoch", sa.Integer()),
        sa.Column("close_stop_generation", BINARY(16)),
        **options,
    )
    for column, suffix in (
        ("launch_reference", "launch"),
        ("browser_session_digest", "browser"),
        ("browser_ticket_digest", "ticket"),
    ):
        op.create_index(
            f"ix_gateway_collab_transport_{suffix}", "gateway_collaboration_transports", [column]
        )
    op.create_table(
        "gateway_collaboration_operations",
        sa.Column("id", BINARY(16), primary_key=True),
        sa.Column("collaboration_id", BINARY(16), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("grant_id", BINARY(16)),
        sa.Column("command_epoch", sa.Integer(), nullable=False),
        sa.Column("close_transport_ids", sa.Text(), nullable=False),
        sa.Column("stop_generation", BINARY(16)),
        sa.Column("result", sa.Text(), nullable=False),
        **options,
    )


def downgrade() -> None:
    raise RuntimeError("FE-010 rollback must preserve collaboration and closure evidence")
