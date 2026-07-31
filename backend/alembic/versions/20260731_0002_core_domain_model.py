"""Create the DEV-002 core domain model.

Revision ID: 20260731_0002
Revises: 20260730_0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op
from app.db.types import UUIDBinary

revision: str = "20260731_0002"
down_revision: str | None = "20260730_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _uuid() -> UUIDBinary:
    return UUIDBinary()


def _datetime() -> sa.types.TypeEngine[object]:
    return mysql.DATETIME(fsp=6)


def _current_timestamp_default() -> sa.TextClause:
    """Match timestamp precision on MySQL while keeping SQLite checks portable."""

    dialect_name = op.get_bind().dialect.name
    expression = "CURRENT_TIMESTAMP(6)" if dialect_name == "mysql" else "CURRENT_TIMESTAMP"
    return sa.text(expression)


def _enum(*values: str, name: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=True, create_constraint=True)


def _common_table_options() -> dict[str, str]:
    return {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("feishu_user_id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("role", _enum("ADMIN", "OPERATOR", name="user_role"), nullable=False),
        sa.Column("status", _enum("ACTIVE", "DISABLED", name="user_status"), nullable=False),
        sa.Column("last_login_at", _datetime(), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("feishu_user_id", name="uq_users_feishu_user_id"),
        **_common_table_options(),
    )
    op.create_index("ix_users_status", "users", ["status"], unique=False)

    op.create_table(
        "hospitals",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("external_hospital_id", sa.String(length=128), nullable=False),
        sa.Column("feishu_record_id", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("region", sa.String(length=128), nullable=True),
        sa.Column("source_status", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("source_updated_at", _datetime(), nullable=True),
        sa.Column("last_synced_at", _datetime(), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_hospitals"),
        sa.UniqueConstraint("external_hospital_id", name="uq_hospitals_external_hospital_id"),
        sa.UniqueConstraint("feishu_record_id", name="uq_hospitals_feishu_record_id"),
        **_common_table_options(),
    )
    op.create_index("ix_hospitals_enabled", "hospitals", ["enabled"], unique=False)
    op.create_index("ix_hospitals_source_status", "hospitals", ["source_status"], unique=False)

    op.create_table(
        "workspace_pools",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("pool_type", sa.String(length=32), nullable=False),
        sa.Column("compatibility_key", sa.String(length=255), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_workspace_pools"),
        sa.UniqueConstraint("name", name="uq_workspace_pools_name"),
        **_common_table_options(),
    )
    op.create_index("ix_workspace_pools_enabled", "workspace_pools", ["enabled"], unique=False)
    op.create_index(
        "ix_workspace_pools_compatibility_key",
        "workspace_pools",
        ["compatibility_key"],
        unique=False,
    )

    op.create_table(
        "remote_environments",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("hospital_id", _uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "environment_type",
            _enum("PRODUCTION", "TEST", "DISASTER_RECOVERY", "OTHER", name="environment_type"),
            nullable=False,
        ),
        sa.Column("vpn_vendor", sa.String(length=128), nullable=True),
        sa.Column("vpn_entry", sa.String(length=512), nullable=True),
        sa.Column("vpn_auth_type", sa.String(length=128), nullable=True),
        sa.Column("bastion_url", sa.String(length=2048), nullable=True),
        sa.Column(
            "workspace_policy",
            _enum("DEDICATED", "POOL", name="workspace_policy"),
            nullable=False,
        ),
        sa.Column("workspace_pool_id", _uuid(), nullable=True),
        sa.Column(
            "status",
            _enum(
                "CONFIGURING",
                "ENABLED",
                "MAINTENANCE",
                "DISABLED",
                name="remote_environment_status",
            ),
            nullable=False,
        ),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.CheckConstraint(
            "(workspace_policy = 'POOL' AND workspace_pool_id IS NOT NULL) OR "
            "(workspace_policy = 'DEDICATED' AND workspace_pool_id IS NULL)",
            name="ck_remote_environments_policy_pool",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name="fk_remote_environments_hospital",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_pool_id"],
            ["workspace_pools.id"],
            name="fk_remote_environments_workspace_pool",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_remote_environments"),
        sa.UniqueConstraint("hospital_id", "name", name="uq_remote_environments_hospital_name"),
        **_common_table_options(),
    )
    op.create_index(
        "ix_remote_environments_hospital_id", "remote_environments", ["hospital_id"], unique=False
    )
    op.create_index(
        "ix_remote_environments_workspace_pool_id",
        "remote_environments",
        ["workspace_pool_id"],
        unique=False,
    )
    op.create_index(
        "ix_remote_environments_status", "remote_environments", ["status"], unique=False
    )

    op.create_table(
        "workspace_instances",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("pool_id", _uuid(), nullable=True),
        sa.Column("dedicated_environment_id", _uuid(), nullable=True),
        sa.Column("proxmox_node", sa.String(length=128), nullable=False),
        sa.Column("proxmox_vm_id", sa.Integer(), nullable=False),
        sa.Column("vm_name", sa.String(length=255), nullable=False),
        sa.Column("vm_ip", sa.String(length=45), nullable=True),
        sa.Column("guacamole_connection_id", sa.String(length=255), nullable=True),
        sa.Column(
            "status",
            _enum(
                "PROVISIONING",
                "AVAILABLE",
                "LEASED",
                "IN_USE",
                "DISCONNECTED",
                "RELEASING",
                "MAINTENANCE",
                "OFFLINE",
                "ERROR",
                name="workspace_instance_status",
            ),
            nullable=False,
        ),
        sa.Column("last_heartbeat_at", _datetime(), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.CheckConstraint(
            "(pool_id IS NULL AND dedicated_environment_id IS NOT NULL) OR "
            "(pool_id IS NOT NULL AND dedicated_environment_id IS NULL)",
            name="ck_workspace_instances_assignment_xor",
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["workspace_pools.id"],
            name="fk_workspace_instances_pool",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["dedicated_environment_id"],
            ["remote_environments.id"],
            name="fk_workspace_instances_dedicated_environment",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_workspace_instances"),
        sa.UniqueConstraint(
            "proxmox_node", "proxmox_vm_id", name="uq_workspace_instances_proxmox_vm"
        ),
        sa.UniqueConstraint(
            "guacamole_connection_id", name="uq_workspace_instances_guacamole_connection"
        ),
        **_common_table_options(),
    )
    op.create_index(
        "ix_workspace_instances_pool_id", "workspace_instances", ["pool_id"], unique=False
    )
    op.create_index(
        "ix_workspace_instances_dedicated_environment_id",
        "workspace_instances",
        ["dedicated_environment_id"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_instances_status", "workspace_instances", ["status"], unique=False
    )

    op.create_table(
        "workspace_leases",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("workspace_instance_id", _uuid(), nullable=False),
        sa.Column("remote_environment_id", _uuid(), nullable=False),
        sa.Column("user_id", _uuid(), nullable=False),
        sa.Column(
            "status",
            _enum(
                "ACTIVE",
                "DISCONNECTED",
                "RELEASING",
                "RELEASED",
                "EXPIRED",
                "FORCE_RELEASED",
                name="workspace_lease_status",
            ),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("ticket_no", sa.String(length=128), nullable=True),
        sa.Column("started_at", _datetime(), nullable=False),
        sa.Column("expected_end_at", _datetime(), nullable=False),
        sa.Column("last_activity_at", _datetime(), nullable=True),
        sa.Column("released_at", _datetime(), nullable=True),
        sa.Column("release_reason", sa.String(length=500), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.Column(
            "updated_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.CheckConstraint(
            "expected_end_at >= started_at", name="ck_workspace_leases_expected_end"
        ),
        sa.CheckConstraint(
            "released_at IS NULL OR released_at >= started_at",
            name="ck_workspace_leases_released_at",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_instance_id"],
            ["workspace_instances.id"],
            name="fk_workspace_leases_workspace_instance",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["remote_environment_id"],
            ["remote_environments.id"],
            name="fk_workspace_leases_remote_environment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_workspace_leases_user", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_workspace_leases"),
        **_common_table_options(),
    )
    op.create_index(
        "ix_workspace_leases_workspace_instance_status",
        "workspace_leases",
        ["workspace_instance_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_leases_user_status", "workspace_leases", ["user_id", "status"], unique=False
    )
    op.create_index(
        "ix_workspace_leases_remote_environment_id",
        "workspace_leases",
        ["remote_environment_id"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_leases_expected_end_at", "workspace_leases", ["expected_end_at"], unique=False
    )

    op.create_table(
        "workspace_lease_slots",
        sa.Column("workspace_instance_id", _uuid(), nullable=False),
        sa.Column("lease_id", _uuid(), nullable=False),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["workspace_instance_id"],
            ["workspace_instances.id"],
            name="fk_workspace_lease_slots_workspace_instance",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["workspace_leases.id"],
            name="fk_workspace_lease_slots_lease",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_instance_id", name="pk_workspace_lease_slots"),
        sa.UniqueConstraint("lease_id", name="uq_workspace_lease_slots_lease_id"),
        **_common_table_options(),
    )
    op.create_index(
        "ix_workspace_lease_slots_lease_id", "workspace_lease_slots", ["lease_id"], unique=False
    )

    op.create_table(
        "remote_sessions",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("lease_id", _uuid(), nullable=False),
        sa.Column("guacamole_session_id", sa.String(length=255), nullable=False),
        sa.Column("connected_at", _datetime(), nullable=False),
        sa.Column("disconnected_at", _datetime(), nullable=True),
        sa.Column("disconnect_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.CheckConstraint(
            "disconnected_at IS NULL OR disconnected_at >= connected_at",
            name="ck_remote_sessions_disconnected_at",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["workspace_leases.id"],
            name="fk_remote_sessions_lease",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_remote_sessions"),
        sa.UniqueConstraint("guacamole_session_id", name="uq_remote_sessions_guacamole_session_id"),
        **_common_table_options(),
    )
    op.create_index("ix_remote_sessions_lease_id", "remote_sessions", ["lease_id"], unique=False)
    op.create_index(
        "ix_remote_sessions_connected_at", "remote_sessions", ["connected_at"], unique=False
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("actor_user_id", _uuid(), nullable=True),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("object_type", sa.String(length=128), nullable=False),
        sa.Column("object_id", _uuid(), nullable=True),
        sa.Column("result", sa.String(length=32), nullable=False),
        sa.Column("source_ip", sa.String(length=45), nullable=True),
        sa.Column("change_summary", sa.JSON(), nullable=True),
        sa.Column(
            "occurred_at", _datetime(), server_default=_current_timestamp_default(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name="fk_audit_logs_actor_user", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
        **_common_table_options(),
    )
    op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"], unique=False)
    op.create_index(
        "ix_audit_logs_object", "audit_logs", ["object_type", "object_id"], unique=False
    )
    op.create_index("ix_audit_logs_occurred_at", "audit_logs", ["occurred_at"], unique=False)
    op.create_index("ix_audit_logs_action_result", "audit_logs", ["action", "result"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_audit_logs_action_result", table_name="audit_logs")
    op.drop_index("ix_audit_logs_occurred_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_object", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor_user_id", table_name="audit_logs")
    op.drop_table("audit_logs")

    op.drop_index("ix_remote_sessions_connected_at", table_name="remote_sessions")
    op.drop_index("ix_remote_sessions_lease_id", table_name="remote_sessions")
    op.drop_table("remote_sessions")

    op.drop_index("ix_workspace_lease_slots_lease_id", table_name="workspace_lease_slots")
    op.drop_table("workspace_lease_slots")

    op.drop_index("ix_workspace_leases_expected_end_at", table_name="workspace_leases")
    op.drop_index("ix_workspace_leases_remote_environment_id", table_name="workspace_leases")
    op.drop_index("ix_workspace_leases_user_status", table_name="workspace_leases")
    op.drop_index("ix_workspace_leases_workspace_instance_status", table_name="workspace_leases")
    op.drop_table("workspace_leases")

    op.drop_index("ix_workspace_instances_status", table_name="workspace_instances")
    op.drop_index(
        "ix_workspace_instances_dedicated_environment_id", table_name="workspace_instances"
    )
    op.drop_index("ix_workspace_instances_pool_id", table_name="workspace_instances")
    op.drop_table("workspace_instances")

    op.drop_index("ix_remote_environments_status", table_name="remote_environments")
    op.drop_index("ix_remote_environments_workspace_pool_id", table_name="remote_environments")
    op.drop_index("ix_remote_environments_hospital_id", table_name="remote_environments")
    op.drop_table("remote_environments")

    op.drop_index("ix_workspace_pools_compatibility_key", table_name="workspace_pools")
    op.drop_index("ix_workspace_pools_enabled", table_name="workspace_pools")
    op.drop_table("workspace_pools")

    op.drop_index("ix_hospitals_source_status", table_name="hospitals")
    op.drop_index("ix_hospitals_enabled", table_name="hospitals")
    op.drop_table("hospitals")

    op.drop_index("ix_users_status", table_name="users")
    op.drop_table("users")
