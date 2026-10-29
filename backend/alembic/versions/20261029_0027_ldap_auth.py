"""Add approved LDAP subjects, durable limits and session freshness.

Revision ID: 20261029_0027
Revises: 20261019_0026
Each MySQL DDL prefix is verified on restart; unknown layouts stop explicitly.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

from alembic import op
from app.db.types import UUIDBinary

revision = "20261029_0027"
down_revision = "20261019_0026"
branch_labels = depends_on = None


def tables():
    metadata = sa.MetaData()
    sa.Table("users", metadata, sa.Column("id", UUIDBinary(), primary_key=True))
    options = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}
    state = sa.Table(
        "ldap_identity_states",
        metadata,
        sa.Column(
            "user_id",
            UUIDBinary(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("directory_id", sa.String(36), nullable=False),
        sa.Column("object_guid", UUIDBinary(), nullable=False),
        sa.Column("login_name", sa.String(320), nullable=False),
        sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", DATETIME(fsp=6), nullable=True),
        sa.Column(
            "created_at",
            DATETIME(fsp=6),
            nullable=False,
            server_default=sa.text(
                "CURRENT_TIMESTAMP(6)"
                if op.get_bind().dialect.name == "mysql"
                else "CURRENT_TIMESTAMP"
            ),
        ),
        sa.Column(
            "updated_at",
            DATETIME(fsp=6),
            nullable=False,
            server_default=sa.text(
                "CURRENT_TIMESTAMP(6)"
                if op.get_bind().dialect.name == "mysql"
                else "CURRENT_TIMESTAMP"
            ),
        ),
        sa.UniqueConstraint("directory_id", "object_guid", name="uq_ldap_identity_subject"),
        **options,
    )
    source = sa.Table(
        "ldap_source_limits",
        metadata,
        sa.Column("source_hash", sa.String(64), primary_key=True),
        sa.Column("window_started_at", DATETIME(fsp=6), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        **options,
    )
    guard = sa.Table(
        "auth_admin_guard", metadata, sa.Column("id", sa.Integer(), primary_key=True), **options
    )
    return state, source, guard


def canonical_default(value):
    return str(value).replace("'", "").replace('"', "").lower() if value is not None else None


def check_columns(table, expected):
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    actual = {c["name"]: c for c in inspector.get_columns(table)}
    for column in expected:
        found = actual.get(column.name)
        if found is None:
            raise RuntimeError("LDAP_MIGRATION_COLUMN_DRIFT")
        wanted_type = column.type.dialect_impl(bind.dialect).compile(dialect=bind.dialect).upper()
        actual_type = found["type"].compile(dialect=bind.dialect).upper()
        if (
            actual_type != wanted_type
            or found["nullable"] != column.nullable
            or canonical_default(found.get("default"))
            != canonical_default(column.server_default.arg if column.server_default else None)
        ):
            raise RuntimeError("LDAP_MIGRATION_COLUMN_DRIFT")


def upgrade():
    bind = op.get_bind()
    additions = (
        sa.Column("ldap_verified_at", DATETIME(fsp=6), nullable=True),
        sa.Column("ldap_identity_key", sa.String(73), nullable=True),
    )
    for column in additions:
        names = {c["name"] for c in sa.inspect(bind).get_columns("auth_sessions")}
        if column.name not in names:
            op.add_column("auth_sessions", column)
        check_columns("auth_sessions", [column])
    for table in tables():
        if not sa.inspect(bind).has_table(table.name):
            table.create(bind)
        if {c["name"] for c in sa.inspect(bind).get_columns(table.name)} != set(
            table.columns.keys()
        ):
            raise RuntimeError("LDAP_MIGRATION_TABLE_DRIFT")
        check_columns(table.name, table.columns)
        inspector = sa.inspect(bind)
        if set(inspector.get_pk_constraint(table.name)["constrained_columns"]) != {
            c.name for c in table.primary_key
        }:
            raise RuntimeError("LDAP_MIGRATION_CONSTRAINT_DRIFT")
        if table.name == "ldap_identity_states":
            uniques = {
                tuple(c["column_names"]) for c in inspector.get_unique_constraints(table.name)
            }
            fks = inspector.get_foreign_keys(table.name)
            if ("directory_id", "object_guid") not in uniques or not any(
                f["constrained_columns"] == ["user_id"]
                and f["referred_table"] == "users"
                and f["referred_columns"] == ["id"]
                and f.get("options", {}).get("ondelete") in (None, "RESTRICT", "NO ACTION")
                for f in fks
            ):
                raise RuntimeError("LDAP_MIGRATION_CONSTRAINT_DRIFT")
        if bind.dialect.name == "mysql":
            options = inspector.get_table_options(table.name)
            if str(options.get("mysql_engine", "")).lower() != "innodb" or not str(
                options.get("mysql_collate", "")
            ).startswith("utf8mb4"):
                raise RuntimeError("LDAP_MIGRATION_TABLE_OPTIONS_DRIFT")
    statement = "INSERT IGNORE" if bind.dialect.name == "mysql" else "INSERT OR IGNORE"
    bind.execute(sa.text(statement + " INTO auth_admin_guard (id) VALUES (1)"))
    if bind.execute(sa.text("SELECT id FROM auth_admin_guard")).scalars().all() != [1]:
        raise RuntimeError("LDAP_MIGRATION_GUARD_DRIFT")


def downgrade():
    bind = op.get_bind()
    for query in (
        "SELECT COUNT(*) FROM user_identities WHERE provider='LDAP'",
        "SELECT COUNT(*) FROM auth_sessions WHERE provider='LDAP'",
        "SELECT COUNT(*) FROM ldap_identity_states",
    ):
        if bind.execute(sa.text(query)).scalar_one():
            raise RuntimeError("LDAP_DOWNGRADE_DATA_PRESENT")
    for table in reversed(tables()):
        op.drop_table(table.name)
    op.drop_column("auth_sessions", "ldap_identity_key")
    op.drop_column("auth_sessions", "ldap_verified_at")
