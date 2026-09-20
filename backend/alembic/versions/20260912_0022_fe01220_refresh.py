"""Add durable Proxmox observation fencing and refresh-worker coordination.

Revision ID: 20260912_0022
Revises: 20260901_0021

Alembic downgrade is deliberately blocked by default so the revision pointer
cannot move while additive observation state remains in use.  The normal
compatibility rollback is an operational runbook that disables the worker and
keeps this schema.  Dropping the additive schema requires the explicit
destructive-downgrade gate below and a separate maintenance window.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260912_0022"
down_revision: str | None = "20260901_0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[Any]:
    return mysql.DATETIME(fsp=6)


def _singleton_id_type() -> sa.types.TypeEngine[Any]:
    """Use portable INTEGER fixtures while keeping MySQL's TINYINT DDL."""

    return sa.Integer().with_variant(mysql.TINYINT(), "mysql")


def _hash_type() -> sa.types.TypeEngine[Any]:
    """Use portable CHAR fixtures while keeping MySQL CHAR(64) DDL."""

    return sa.CHAR(64).with_variant(mysql.CHAR(64), "mysql")


class _DDLGuard:
    """Fail closed before/after each DDL operation in the MySQL window."""

    def __init__(self, bind: sa.Connection) -> None:
        self.bind = bind
        self.started = time.monotonic()
        if bind.dialect.name == "mysql":
            bind.execute(sa.text("SET SESSION lock_wait_timeout = 5"))
            bind.execute(sa.text("SET SESSION innodb_lock_wait_timeout = 5"))

    def check(self) -> None:
        if self.bind.dialect.name == "mysql" and time.monotonic() - self.started > 60:
            raise RuntimeError(
                "FE012-20 migration exceeded the 60-second DDL budget; "
                "stop and inspect the actual schema before retrying"
            )

    def run(self, operation: Callable[..., object], *args: object, **kwargs: object) -> object:
        self.check()
        result = operation(*args, **kwargs)
        self.check()
        return result


def _add_column_if_missing(table: str, column: sa.Column[Any], *, guard: _DDLGuard) -> None:
    bind = op.get_bind()
    names = {item["name"] for item in sa.inspect(bind).get_columns(table)}
    if column.name not in names:
        guard.run(op.add_column, table, column)


def _create_control_table(*, guard: _DDLGuard) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("proxmox_refresh_control"):
        guard.run(
            op.create_table,
            "proxmox_refresh_control",
            sa.Column(
                "id",
                _singleton_id_type(),
                nullable=False,
                server_default="1",
            ),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("owner_hash", _hash_type(), nullable=True),
            sa.Column("claim_until", _datetime(), nullable=True),
            sa.Column("heartbeat_at", _datetime(), nullable=True),
            sa.Column("circuit_until", _datetime(), nullable=True),
            sa.Column("cursor_instance_id", UUIDBinary(), nullable=True),
            sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("time_block", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("pending_instance_id", UUIDBinary(), nullable=True),
            sa.Column("pending_generation", sa.BigInteger(), nullable=True),
            sa.Column("pending_owner_hash", _hash_type(), nullable=True),
            sa.Column("pending_binding_revision", sa.BigInteger(), nullable=True),
            sa.Column("pending_binding_hash", _hash_type(), nullable=True),
            sa.Column("pending_deadline", _datetime(), nullable=True),
            sa.CheckConstraint("id = 1", name="ck_proxmox_refresh_control_singleton"),
            sa.CheckConstraint(
                "consecutive_failures >= 0",
                name="ck_proxmox_refresh_control_consecutive_failures",
            ),
            sa.PrimaryKeyConstraint("id", name="pk_proxmox_refresh_control"),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )

    if bind.dialect.name == "mysql":
        bind.execute(
            sa.text(
                "INSERT IGNORE INTO proxmox_refresh_control "
                "(id, enabled, consecutive_failures, time_block) VALUES (1, 0, 0, 0)"
            )
        )
    else:
        bind.execute(
            sa.text(
                "INSERT OR IGNORE INTO proxmox_refresh_control "
                "(id, enabled, consecutive_failures, time_block) VALUES (1, 0, 0, 0)"
            )
        )


def upgrade() -> None:
    bind = op.get_bind()
    guard = _DDLGuard(bind)
    for name, column in (
        (
            "observation_generation",
            sa.Column(
                "observation_generation",
                sa.BigInteger(),
                nullable=False,
                server_default="0",
            ),
        ),
        (
            "observation_applied_generation",
            sa.Column(
                "observation_applied_generation",
                sa.BigInteger(),
                nullable=False,
                server_default="0",
            ),
        ),
        (
            "observation_binding_revision",
            sa.Column(
                "observation_binding_revision",
                sa.BigInteger(),
                nullable=False,
                server_default="0",
            ),
        ),
        (
            "observation_settled_generation",
            sa.Column(
                "observation_settled_generation",
                sa.BigInteger(),
                nullable=False,
                server_default="0",
            ),
        ),
        ("observation_started_at", sa.Column("observation_started_at", _datetime(), nullable=True)),
        (
            "observation_received_at",
            sa.Column("observation_received_at", _datetime(), nullable=True),
        ),
        (
            "observation_deadline_at",
            sa.Column("observation_deadline_at", _datetime(), nullable=True),
        ),
        (
            "observation_binding_hash",
            sa.Column("observation_binding_hash", _hash_type(), nullable=True),
        ),
        (
            "proxmox_refresh_claim_hash",
            sa.Column("proxmox_refresh_claim_hash", _hash_type(), nullable=True),
        ),
        (
            "proxmox_refresh_claim_until",
            sa.Column("proxmox_refresh_claim_until", _datetime(), nullable=True),
        ),
        (
            "proxmox_refresh_next_attempt_at",
            sa.Column("proxmox_refresh_next_attempt_at", _datetime(), nullable=True),
        ),
        (
            "proxmox_refresh_failure_count",
            sa.Column(
                "proxmox_refresh_failure_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        ),
        ("observation_result", sa.Column("observation_result", sa.String(16), nullable=True)),
    ):
        del name
        _add_column_if_missing("workspace_instances", column, guard=guard)

    inspector = sa.inspect(bind)
    existing_indexes = {item["name"] for item in inspector.get_indexes("workspace_instances")}
    for name, columns in (
        (
            "ix_workspace_instances_refresh_scan",
            ["status", "reuse_status", "id"],
        ),
        (
            "ix_workspace_instances_refresh_due",
            ["proxmox_refresh_next_attempt_at", "id"],
        ),
    ):
        if name not in existing_indexes:
            guard.run(op.create_index, name, "workspace_instances", columns)

    # MySQL enforces the two new value-domain checks.  SQLite's ALTER TABLE
    # implementation cannot add a named check constraint without rebuilding
    # the existing table; the portable migration still preserves the fields
    # and the ORM contract for local fixtures.
    if bind.dialect.name == "mysql":
        existing_checks = {
            item.get("name") for item in inspector.get_check_constraints("workspace_instances")
        }
        for name, condition in (
            (
                "ck_workspace_instances_refresh_failure_count",
                "proxmox_refresh_failure_count >= 0",
            ),
            (
                "ck_workspace_instances_observation_result",
                "observation_result IS NULL OR observation_result IN ('SUCCESS', 'FAILURE')",
            ),
        ):
            if name not in existing_checks:
                guard.run(
                    op.create_check_constraint,
                    name,
                    "workspace_instances",
                    condition,
                )

    _create_control_table(guard=guard)


def _assert_no_in_flight_state() -> None:
    bind = op.get_bind()
    control = (
        bind.execute(
            sa.text(
                "SELECT owner_hash, claim_until, pending_instance_id, pending_generation, "
                "pending_owner_hash, pending_binding_revision, "
                "pending_binding_hash, pending_deadline "
                "FROM proxmox_refresh_control WHERE id = 1"
            )
        )
        .mappings()
        .first()
    )
    if control and any(
        control[key] is not None
        for key in (
            "owner_hash",
            "claim_until",
            "pending_instance_id",
            "pending_generation",
            "pending_owner_hash",
            "pending_binding_revision",
            "pending_binding_hash",
            "pending_deadline",
        )
    ):
        raise RuntimeError(
            "FE-012-20 destructive downgrade requires no refresh owner, claim, "
            "or pending settlement"
        )
    claim = bind.execute(
        sa.text(
            "SELECT 1 FROM workspace_instances "
            "WHERE proxmox_refresh_claim_hash IS NOT NULL "
            "OR proxmox_refresh_claim_until IS NOT NULL "
            "OR observation_deadline_at > "
            + ("UTC_TIMESTAMP(6)" if bind.dialect.name == "mysql" else "CURRENT_TIMESTAMP")
            + " LIMIT 1"
        )
    ).first()
    if claim is not None:
        raise RuntimeError("FE-012-20 destructive downgrade requires no instance refresh claim")


def downgrade() -> None:
    bind = op.get_bind()
    if os.getenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE") != "1":
        raise RuntimeError(
            "FE-012-20 Alembic downgrade is blocked; use the compatibility "
            "rollback runbook and keep the additive schema"
        )

    _assert_no_in_flight_state()
    guard = _DDLGuard(bind)
    inspector = sa.inspect(bind)
    if bind.dialect.name == "mysql":
        existing_checks = {
            item.get("name") for item in inspector.get_check_constraints("workspace_instances")
        }
        for name in (
            "ck_workspace_instances_refresh_failure_count",
            "ck_workspace_instances_observation_result",
        ):
            if name in existing_checks:
                guard.run(
                    op.drop_constraint,
                    name,
                    table_name="workspace_instances",
                    type_="check",
                )
    for name in (
        "ix_workspace_instances_refresh_scan",
        "ix_workspace_instances_refresh_due",
    ):
        if name in {item["name"] for item in inspector.get_indexes("workspace_instances")}:
            guard.run(op.drop_index, name, table_name="workspace_instances")
    if inspector.has_table("proxmox_refresh_control"):
        guard.run(op.drop_table, "proxmox_refresh_control")
    existing_columns = {
        item["name"] for item in sa.inspect(bind).get_columns("workspace_instances")
    }
    for column in (
        "observation_generation",
        "observation_applied_generation",
        "observation_binding_revision",
        "observation_settled_generation",
        "observation_started_at",
        "observation_received_at",
        "observation_deadline_at",
        "observation_binding_hash",
        "proxmox_refresh_claim_hash",
        "proxmox_refresh_claim_until",
        "proxmox_refresh_next_attempt_at",
        "proxmox_refresh_failure_count",
        "observation_result",
    ):
        if column in existing_columns:
            guard.run(op.drop_column, "workspace_instances", column)
