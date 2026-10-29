import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db.models import AuthSession, User, UserIdentity


def migration(connection):
    path = Path(__file__).parents[1] / "alembic/versions/20261029_0027_ldap_auth.py"
    spec = importlib.util.spec_from_file_location("ldap_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = Operations(MigrationContext.configure(connection))
    return module


def old_schema(connection):
    metadata = sa.MetaData()
    User.__table__.to_metadata(metadata)
    UserIdentity.__table__.to_metadata(metadata)
    sessions = AuthSession.__table__.to_metadata(metadata)
    for name in ("ldap_verified_at", "ldap_identity_key"):
        sessions._columns.remove(sessions.c[name])
    metadata.create_all(connection)


def test_upgrade_checks_persisted_prefix_and_retains_old_schema_data():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        old_schema(connection)
        module = migration(connection)
        # Simulate precisely one completed additive DDL before a lost process.
        module.op.add_column(
            "auth_sessions", sa.Column("ldap_verified_at", sa.DateTime(), nullable=True)
        )
        module.upgrade()
        module.upgrade()
        assert {"ldap_identity_states", "ldap_source_limits", "auth_admin_guard"} <= set(
            sa.inspect(connection).get_table_names()
        )
        assert connection.execute(sa.text("SELECT id FROM auth_admin_guard")).scalars().all() == [1]
        module.downgrade()
        assert not {"ldap_identity_key", "ldap_verified_at"} & {
            c["name"] for c in sa.inspect(connection).get_columns("auth_sessions")
        }
        assert {"users", "user_identities", "auth_sessions"} <= set(
            sa.inspect(connection).get_table_names()
        )


def test_wrong_completed_ddl_type_stops_instead_of_stamping_success():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        old_schema(connection)
        module = migration(connection)
        module.op.add_column(
            "auth_sessions", sa.Column("ldap_identity_key", sa.String(1), nullable=True)
        )
        with pytest.raises(RuntimeError, match="LDAP_MIGRATION_COLUMN_DRIFT"):
            module.upgrade()


def test_downgrade_refuses_any_ldap_identity_even_if_no_session():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        old_schema(connection)
        module = migration(connection)
        module.upgrade()
        connection.execute(
            sa.text(
                "INSERT INTO users (id,name,role,status) "
                "VALUES (:id,'Synthetic','OPERATOR','ACTIVE')"
            ),
            {"id": b"a" * 16},
        )
        connection.execute(
            sa.text(
                "INSERT INTO user_identities (id,user_id,provider,external_id) "
                "VALUES (:id,:user,'LDAP','synthetic-subject')"
            ),
            {"id": b"b" * 16, "user": b"a" * 16},
        )
        with pytest.raises(RuntimeError, match="LDAP_DOWNGRADE_DATA_PRESENT"):
            module.downgrade()
