"""FE-013D schema-consumer tests.

The SQLite cases run the real 0026 migration and then exercise the backend
reflection consumer. The MySQL-shape case adapts that reflected migration to
the dialect-specific types the SERVICE preflight receives, so enum and binary
UUID checks are exercised without claiming live MySQL evidence.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session

from app.db.models import (
    GuacamoleMaintenanceFence,
    ResourceOnboardingStage,
    ResourceOnboardingStatus,
)
from app.proxmox.schema_contract import require_onboarding_schema

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic/versions/20261019_0026_fe013d_resource_onboarding.py"
)


def _migration():
    spec = importlib.util.spec_from_file_location("fe013d_schema_migration", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sqlite_onboarding_engine():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        _migration().upgrade()
    try:
        yield engine
    finally:
        engine.dispose()


def _require(engine):
    with engine.connect() as connection:
        require_onboarding_schema(sa.inspect(connection), connection)


class _MysqlReflection:
    """MySQL dialect reflection over the real SQLite migration layout."""

    def __init__(self, connection):
        self._inspector = sa.inspect(connection)
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))

    def has_table(self, table):
        return self._inspector.has_table(table)

    def get_pk_constraint(self, table):
        return self._inspector.get_pk_constraint(table)

    def get_indexes(self, table):
        return self._inspector.get_indexes(table)

    def get_unique_constraints(self, table):
        return self._inspector.get_unique_constraints(table)

    def get_columns(self, table):
        columns = []
        for column in self._inspector.get_columns(table):
            item = dict(column)
            name = item["name"]
            if table == "resource_onboarding_operations":
                if name in {
                    "id",
                    "actor_user_id",
                    "pool_id",
                    "dedicated_environment_id",
                    "instance_id",
                    "result_instance_id",
                    "retry_of",
                }:
                    item["type"] = mysql.BINARY(16)
                elif name in {"mode", "status", "stage"}:
                    values = {
                        "mode": ("CREATE", "CREDENTIAL_UPDATE"),
                        "status": (
                            "AWAITING_INPUT",
                            "QUEUED",
                            "WAITING_FOR_IDLE",
                            "APPLYING",
                            "REGISTERING",
                            "COMPLETED",
                            "FAILED",
                            "NEEDS_ATTENTION",
                        ),
                        "stage": (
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
                        ),
                    }[name]
                    item["type"] = mysql.ENUM(*values)
                elif name in {"pve_selection_marker", "metadata_fingerprint"}:
                    item["type"] = mysql.CHAR(64)
                elif name == "source_version_marker":
                    item["type"] = mysql.CHAR(36)
                elif name in {
                    "operation_key",
                    "proxmox_node",
                    "compatibility_key",
                    "connection_id",
                    "reason_code",
                }:
                    widths = {
                        "operation_key": 36,
                        "proxmox_node": 128,
                        "compatibility_key": 255,
                        "connection_id": 255,
                        "reason_code": 64,
                    }
                    item["type"] = mysql.VARCHAR(widths[name])
                elif name == "proxmox_vm_id":
                    item["type"] = mysql.INTEGER()
                elif name == "last_host_sequence":
                    item["type"] = mysql.BIGINT()
                elif name in {"active_reservation", "credentials_received"}:
                    item["type"] = mysql.TINYINT(1)
                elif name in {"created_at", "updated_at"}:
                    item["type"] = mysql.DATETIME(fsp=6)
            elif table == "guacamole_maintenance_fence":
                if name == "scope":
                    item["type"] = mysql.VARCHAR(32)
                elif name == "holder_operation_id":
                    item["type"] = mysql.BINARY(16)
                elif name == "generation":
                    item["type"] = mysql.BIGINT()
                elif name == "phase":
                    item["type"] = mysql.VARCHAR(32)
                elif name in {"acquired_at", "released_at"}:
                    item["type"] = mysql.DATETIME(fsp=6)
            columns.append(item)
        return columns


def _insert_active_holder(engine):
    with Session(engine) as session:
        holder_id = uuid4()
        table = sa.Table(
            "resource_onboarding_operations", sa.MetaData(), autoload_with=engine,
            resolve_fks=False,
        )
        session.execute(table.insert().values(
            id=holder_id.bytes,
            actor_user_id=uuid4().bytes,
            operation_key=str(uuid4()),
            mode="CREATE",
            proxmox_node="schema-consumer-node",
            proxmox_vm_id=1,
            pve_selection_marker="a" * 64,
            metadata_fingerprint="b" * 64,
            status=ResourceOnboardingStatus.APPLYING,
            stage=ResourceOnboardingStage.PREPARING,
            reason_code="NONE",
            credentials_received=True,
            active_reservation=True,
        ))
        fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
        assert fence is not None
        fence.holder_operation_id = holder_id
        fence.generation = 1
        fence.phase = "APPLYING"
        session.commit()
        return holder_id


def test_real_026_migration_has_exact_backend_consumer_shape(sqlite_onboarding_engine):
    _require(sqlite_onboarding_engine)
    with sqlite_onboarding_engine.connect() as connection:
        tables = set(sa.inspect(connection).get_table_names())
    assert tables == {
        "resource_onboarding_operations",
        "guacamole_maintenance_fence",
    }


def test_mysql_reflection_shape_accepts_valid_held_operation(sqlite_onboarding_engine):
    holder = _insert_active_holder(sqlite_onboarding_engine)
    with sqlite_onboarding_engine.connect() as connection:
        require_onboarding_schema(_MysqlReflection(connection), connection)
    assert holder


@pytest.mark.parametrize("mutation", ("missing_column", "missing_index", "invalid_fence"))
def test_schema_consumer_fails_closed_for_layout_or_fence_drift(sqlite_onboarding_engine, mutation):
    with sqlite_onboarding_engine.begin() as connection:
        if mutation == "missing_column":
            connection.execute(
                sa.text("ALTER TABLE resource_onboarding_operations DROP COLUMN reason_code")
            )
        elif mutation == "missing_index":
            connection.execute(
                sa.text("DROP INDEX ix_resource_onboarding_operations_status_created")
            )
        else:
            connection.execute(
                sa.text(
                    "UPDATE guacamole_maintenance_fence "
                    "SET holder_operation_id=:holder, phase='IDLE' WHERE scope='GLOBAL'"
                ),
                {"holder": b"x" * 16},
            )
    with pytest.raises(RuntimeError, match="CONTROL_SCHEMA_UNAVAILABLE"):
        _require(sqlite_onboarding_engine)


def test_held_fence_requires_active_nonterminal_operation(sqlite_onboarding_engine):
    _insert_active_holder(sqlite_onboarding_engine)
    with sqlite_onboarding_engine.begin() as connection:
        connection.execute(
            sa.text(
                "UPDATE resource_onboarding_operations SET active_reservation=0, status='COMPLETED'"
            )
        )
    with (
        pytest.raises(RuntimeError, match="CONTROL_SCHEMA_UNAVAILABLE"),
        sqlite_onboarding_engine.connect() as connection,
    ):
        require_onboarding_schema(_MysqlReflection(connection), connection)
