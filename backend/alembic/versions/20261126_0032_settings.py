"""Persist platform business policy, sync scheduling and observed HTTPS expiry."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "20261126_0032"
down_revision = "20261126_0031"
branch_labels = depends_on = None


def definitions():
    def key():
        return sa.Column("id", sa.Integer, primary_key=True, nullable=False, autoincrement=False)

    def identity(name):
        return sa.Column(name, sa.LargeBinary().with_variant(mysql.BINARY(16), "mysql"))

    return {
        "workspace_duration_policy": [
            key(),
            sa.Column("revision", sa.Integer, nullable=False),
            sa.Column("options_minutes", sa.JSON, nullable=False),
            sa.Column("default_request_minutes", sa.Integer, nullable=False),
            sa.Column("default_renew_minutes", sa.Integer, nullable=False),
            sa.Column("max_minutes", sa.Integer, nullable=False),
        ],
        "feishu_sync_schedule": [
            key(),
            sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
            sa.Column("interval_seconds", sa.Integer),
            sa.Column("worker_default_seconds", sa.Integer),
            sa.Column("next_run_at", mysql.DATETIME(fsp=6)),
            identity("pending_request_id"),
            sa.Column("pending_requested_at", mysql.DATETIME(fsp=6)),
            identity("pending_actor_id"),
            identity("last_run_id"),
        ],
        "browser_certificate_observations": [
            key(),
            sa.Column("observed_at", mysql.DATETIME(fsp=6), nullable=False),
            sa.Column("expires_at", mysql.DATETIME(fsp=6), nullable=False),
        ],
    }


def upgrade():
    offline = op.get_context().as_sql
    for name, columns in definitions().items():
        if not offline:
            bind = op.get_bind()
            inspector = sa.inspect(bind)
            if inspector.has_table(name):
                # MySQL table DDL can be durable before alembic_version advances.
                expected = {
                    c.name: (
                        c.type.compile(dialect=bind.dialect).upper(),
                        c.nullable,
                        str(c.server_default.arg) if c.server_default else None,
                    )
                    for c in columns
                }
                reflected = {
                    c["name"]: (
                        c["type"].compile(dialect=bind.dialect).upper(),
                        c["nullable"],
                        str(c["default"]).strip("'") if c["default"] is not None else None,
                    )
                    for c in inspector.get_columns(name)
                }
                if (
                    inspector.get_pk_constraint(name)["constrained_columns"] != ["id"]
                    or expected != reflected
                ):
                    raise RuntimeError(f"Unexpected existing settings table: {name}")
                if bind.scalar(sa.text(f"SELECT 1 FROM {name} LIMIT 1")):
                    raise RuntimeError(f"Existing settings table already contains data: {name}")
                continue
        op.create_table(name, *columns, mysql_engine="InnoDB", mysql_charset="utf8mb4")


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Settings downgrade requires an online configuration check")
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("workspace_duration_policy") and bind.scalar(
        sa.text("SELECT 1 FROM workspace_duration_policy LIMIT 1")
    ):
        raise RuntimeError("Stored workspace duration policy requires a compatible release")
    if inspector.has_table("feishu_sync_schedule") and bind.scalar(
        sa.text(
            "SELECT 1 FROM feishu_sync_schedule WHERE interval_seconds IS NOT NULL "
            "OR pending_request_id IS NOT NULL LIMIT 1"
        )
    ):
        raise RuntimeError("Stored sync policy or pending request requires a compatible release")
    for name in reversed(definitions()):
        if inspector.has_table(name):
            op.drop_table(name)
