"""Add secret-free FE-013D onboarding operations and Guacamole fence.

Revision ID: 20261019_0026
Revises: 20261016_0025

The operation and fence rows are additive.  A compatibility downgrade keeps
the rows because deleting them could strand a host job or erase registration
evidence; the normal rollback path runs an older binary against the retained
schema.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20261019_0026"
down_revision: str | None = "20261016_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _timestamp_default() -> sa.TextClause:
    return sa.text(
        "CURRENT_TIMESTAMP(6)" if op.get_bind().dialect.name == "mysql" else "CURRENT_TIMESTAMP"
    )


def _enum(*values: str, name: str) -> sa.types.TypeEngine[object]:
    return sa.Enum(
        *values,
        name=name,
        native_enum=True,
        create_constraint=True,
    )


def _create_operation_table() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table("resource_onboarding_operations"):
        return
    op.create_table(
        "resource_onboarding_operations",
        sa.Column("id", UUIDBinary(), nullable=False),
        sa.Column("actor_user_id", UUIDBinary(), nullable=False),
        sa.Column("operation_key", sa.String(length=36), nullable=False),
        sa.Column(
            "mode",
            _enum("CREATE", "CREDENTIAL_UPDATE", name="resource_onboarding_mode"),
            nullable=False,
        ),
        sa.Column("proxmox_node", sa.String(length=128), nullable=False),
        sa.Column("proxmox_vm_id", sa.Integer(), nullable=False),
        sa.Column("pve_selection_marker", mysql.CHAR(64), nullable=False),
        sa.Column("source_version_marker", mysql.CHAR(36), nullable=True),
        sa.Column("pool_id", UUIDBinary(), nullable=True),
        sa.Column("dedicated_environment_id", UUIDBinary(), nullable=True),
        sa.Column("compatibility_key", sa.String(length=255), nullable=True),
        sa.Column("instance_id", UUIDBinary(), nullable=True),
        sa.Column("active_reservation", sa.Boolean(), nullable=True, server_default="1"),
        sa.Column("connection_id", sa.String(length=255), nullable=True),
        sa.Column("result_instance_id", UUIDBinary(), nullable=True),
        sa.Column("metadata_fingerprint", mysql.CHAR(64), nullable=False),
        sa.Column("retry_of", UUIDBinary(), nullable=True),
        sa.Column(
            "status",
            _enum(
                "AWAITING_INPUT",
                "QUEUED",
                "WAITING_FOR_IDLE",
                "APPLYING",
                "REGISTERING",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
                name="resource_onboarding_status",
            ),
            nullable=False,
            server_default="AWAITING_INPUT",
        ),
        sa.Column(
            "stage",
            _enum(
                "AWAITING_INPUT",
                "ACCEPTED",
                "WAITING_FOR_IDLE",
                "PREPARING",
                "STAGING",
                "APPLYING_CATALOG",
                "VERIFYING_JAVA",
                "ACTIVATING",
                "REGISTERING",
                "REGISTERED",
                "ENDING_MAINTENANCE",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
                name="resource_onboarding_stage",
            ),
            nullable=False,
            server_default="AWAITING_INPUT",
        ),
        sa.Column("reason_code", sa.String(length=64), nullable=False, server_default="NONE"),
        sa.Column("last_host_sequence", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("credentials_received", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("created_at", _datetime(), nullable=False, server_default=_timestamp_default()),
        sa.Column("updated_at", _datetime(), nullable=False, server_default=_timestamp_default()),
        sa.CheckConstraint("proxmox_vm_id >= 0", name="ck_resource_onboarding_operations_vm_id"),
        sa.CheckConstraint(
            "last_host_sequence >= 0", name="ck_resource_onboarding_operations_sequence"
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="fk_resource_onboarding_operations_actor",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["workspace_pools.id"],
            name="fk_resource_onboarding_operations_pool",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["dedicated_environment_id"],
            ["remote_environments.id"],
            name="fk_resource_onboarding_operations_dedicated_environment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["instance_id"],
            ["workspace_instances.id"],
            name="fk_resource_onboarding_operations_instance",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["result_instance_id"],
            ["workspace_instances.id"],
            name="fk_resource_onboarding_operations_result_instance",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["retry_of"],
            ["resource_onboarding_operations.id"],
            name="fk_resource_onboarding_operations_retry_of",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_resource_onboarding_operations"),
        sa.UniqueConstraint(
            "actor_user_id",
            "operation_key",
            name="uq_resource_onboarding_operations_actor_key",
        ),
        sa.UniqueConstraint(
            "proxmox_node",
            "proxmox_vm_id",
            "active_reservation",
            name="uq_resource_onboarding_operations_vm_active_reservation",
        ),
        sa.UniqueConstraint(
            "instance_id",
            "active_reservation",
            name="uq_resource_onboarding_operations_instance_active_reservation",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "ix_resource_onboarding_operations_target",
        "resource_onboarding_operations",
        ["proxmox_node", "proxmox_vm_id", "status"],
    )
    op.create_index(
        "ix_resource_onboarding_operations_status_created",
        "resource_onboarding_operations",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_resource_onboarding_operations_result_instance",
        "resource_onboarding_operations",
        ["result_instance_id"],
    )
    op.create_index(
        "ix_resource_onboarding_operations_instance",
        "resource_onboarding_operations",
        ["instance_id", "status"],
    )


def _create_fence_table() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("guacamole_maintenance_fence"):
        op.create_table(
            "guacamole_maintenance_fence",
            sa.Column("scope", sa.String(length=32), nullable=False),
            sa.Column("holder_operation_id", UUIDBinary(), nullable=True),
            sa.Column("generation", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("phase", sa.String(length=32), nullable=False, server_default="IDLE"),
            sa.Column("acquired_at", _datetime(), nullable=True),
            sa.Column("released_at", _datetime(), nullable=True),
            sa.CheckConstraint("generation >= 0", name="ck_guacamole_maintenance_fence_generation"),
            sa.CheckConstraint(
                "phase IN ('IDLE', 'APPLYING', 'REGISTERING', 'ENDING_MAINTENANCE')",
                name="ck_guacamole_maintenance_fence_phase",
            ),
            sa.ForeignKeyConstraint(
                ["holder_operation_id"],
                ["resource_onboarding_operations.id"],
                name="fk_guacamole_maintenance_fence_holder",
                ondelete="RESTRICT",
            ),
            sa.PrimaryKeyConstraint("scope", name="pk_guacamole_maintenance_fence"),
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
        )
    if bind.dialect.name == "mysql":
        bind.execute(
            sa.text(
                "INSERT IGNORE INTO guacamole_maintenance_fence "
                "(scope, generation, phase) VALUES ('GLOBAL', 0, 'IDLE')"
            )
        )
    else:
        bind.execute(
            sa.text(
                "INSERT OR IGNORE INTO guacamole_maintenance_fence "
                "(scope, generation, phase) VALUES ('GLOBAL', 0, 'IDLE')"
            )
        )


def upgrade() -> None:
    _create_operation_table()
    _create_fence_table()


def downgrade() -> None:
    raise RuntimeError("FE013D_ONBOARDING_DOWNGRADE_REQUIRES_COMPATIBILITY_ROLLBACK")
