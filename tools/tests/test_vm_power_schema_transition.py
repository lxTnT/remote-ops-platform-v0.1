"""Exercise the exact upgrade pair, new table projection and external-effect maintenance gates."""

import sqlite3
import sys
from pathlib import Path

import pytest
from test_ldap_full_schema_consumers import Inspector

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.config import HOSPITAL_ACCESS_KEY
from runtime_release.core import ReleaseError
from runtime_release.schema_native import NativeSchemaTransition
from runtime_release.schema_transition import (
    _migration_graph,
    fe010_schema_mode,
    require_hospital_access_transition,
)
from runtime_release.schema_versions import (
    BACKEND_0032,
    BACKEND_0033,
    BACKEND_0034,
    BACKEND_0035,
    BACKEND_0036,
    BACKEND_0039,
    BACKEND_0040,
    GATEWAY_0004,
    require_schema_source_commit,
    spec_schema_pair,
)

from app.db.models import VmSnapshotCapability, VmSnapshotOperation
from app.workspaces.vm_power import VmPowerControl, VmPowerOperation, VmPowerPolicy
from app.workspaces.wake_request import WorkspaceWakeRequest


def test_company_power_upgrade_preserves_both_migration_steps_and_source_identity():
    contract = {"revisions": {BACKEND_0032: None, BACKEND_0033: BACKEND_0032, BACKEND_0034: BACKEND_0033}}
    assert _migration_graph(contract, BACKEND_0032, BACKEND_0034)
    require_schema_source_commit(BACKEND_0032, BACKEND_0034, "c1d09acefb32bb80cb365ec75f92d29a613b57db")
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0032, BACKEND_0034, "a" * 40)
    contract["revisions"][BACKEND_0034] = BACKEND_0032
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_GRAPH_INVALID"):
        _migration_graph(contract, BACKEND_0032, BACKEND_0034)


def test_preference_projection_keeps_historical_pilot_data_and_validates_defaults():
    native = object.__new__(NativeSchemaTransition)
    native.target_head = BACKEND_0034
    for source, excludes_power_tables in ((BACKEND_0032, True), (BACKEND_0033, False)):
        native.source_head = source
        projection = native.data_projection_exclusions()
        assert "vm_power_revision" in projection and "resource_onboarding_operations" in projection
        assert ("vm_power_controls" in projection) is excludes_power_tables
    native.sql = lambda sql: b"0\n0\n"
    native.assert_migrated_power_preferences()
    native.sql = lambda sql: b"1\n0\n"
    with pytest.raises(ReleaseError, match="SCHEMA_POWER_PREFERENCE_MIGRATION_INVALID"):
        native.assert_migrated_power_preferences()


def test_upgrade_pair_retains_policies_and_existing_tables():
    source = {
        "backend": {"heads": [BACKEND_0032]},
        "gateway": {"heads": [GATEWAY_0004]},
    }
    target = {
        "backend": {"heads": [BACKEND_0033]},
        "gateway": {"heads": [GATEWAY_0004]},
    }
    assert fe010_schema_mode(source, target, ["api"]) == "app_upgrade"
    assert fe010_schema_mode(target, target, ["api"]) == "retained_rollback"
    require_schema_source_commit(
        BACKEND_0032, BACKEND_0033, "c6fd19585fc74d9a5c97f0b4374ff95a68885c43"
    )
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0032, BACKEND_0033, "a" * 40)
    live = {HOSPITAL_ACCESS_KEY: "true", "APP_LDAP_SELF_SERVICE_ENABLED": "true"}
    assert not require_hospital_access_transition(
        BACKEND_0032, BACKEND_0033, live, live
    )
    with pytest.raises(ReleaseError, match="SCHEMA_SETTINGS_ACCESS_POLICY_DRIFT"):
        require_hospital_access_transition(
            BACKEND_0032, BACKEND_0033, live, {HOSPITAL_ACCESS_KEY: "true"}
        )
    for prev, mode in (
        (BACKEND_0032, "app_upgrade"),
        (BACKEND_0033, "retained_rollback"),
    ):
        assert spec_schema_pair(
            {
                "version": 2,
                "mode": mode,
                "source": {"head": prev},
                "target": {"head": BACKEND_0033},
                "gateway": {
                    "source": {"head": GATEWAY_0004},
                    "target": {"head": GATEWAY_0004},
                },
            }
        ) == (prev, BACKEND_0033)
        native = object.__new__(NativeSchemaTransition)
        native.source_head, native.target_head = prev, BACKEND_0033
        exclude = native.data_projection_exclusions()
        if prev == BACKEND_0032:
            assert (
                exclude
                == " AND TABLE_NAME NOT IN ('vm_power_policy','vm_power_controls','vm_power_operations','workspace_wake_requests')"
            )
        else:
            assert not exclude


@pytest.mark.parametrize("head", [BACKEND_0033, BACKEND_0039, BACKEND_0040])
@pytest.mark.parametrize("busy", [None, "controls", "operations", "acquisitions"])
def test_retained_power_operations_cannot_slip_past_activity_gate(busy, head):
    native = object.__new__(NativeSchemaTransition)
    native.source_head = head

    def read(sql):
        checks = sql.strip(";").split(";")
        additions = [q for q in checks if "vm_power_" in q or "WORKSPACE_STARTING" in q]
        assert len(additions) == 3
        assert (
            "capability_observed_at>=UTC_TIMESTAMP(6)-INTERVAL 90 SECOND"
            in additions[0]
        )
        assert (
            "wake_request_id IS NOT NULL" in additions[0]
            and "'READY'" not in additions[0]
        )
        assert "NOT IN ('SUCCEEDED','FAILED')" in additions[1]
        assert "lease_id IS NULL" in additions[2]
        return "\n".join(
            "1" if busy and q in additions and busy in q else "0" for q in checks
        ).encode()

    native.sql = read
    if busy:
        with pytest.raises(ReleaseError, match="SCHEMA_WRITER_ACTIVITY_PRESENT"):
            native.assert_no_activity()
    else:
        native.assert_no_activity()


def test_dormant_only_counts_as_idle_on_0040_after_verified_enrollment_and_worker_drain():
    native = object.__new__(NativeSchemaTransition)
    native.source_head = BACKEND_0039
    native.target_head = BACKEND_0040
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE vm_power_controls(instance_id, phase, operation_id, wake_request_id, idle_due_at,
            target_digest, scope_environment_id, enabled, capability_observed_at);
        INSERT INTO vm_power_controls VALUES(1,'DORMANT',NULL,NULL,NULL,'fixture',2,1,0);
        CREATE TABLE vm_power_enrollments(instance_id, target_digest, environment_id, mode, exclusive);
        INSERT INTO vm_power_enrollments VALUES(1,'fixture',2,'AUTO',1);
    """)
    actual = BACKEND_0039

    def read(sql):
        if sql.startswith("SELECT version_num"):
            return actual.encode()
        counts = []
        for statement in sql.strip(";").split(";"):
            if "FROM vm_power_controls" in statement:
                check = statement.replace("BINARY ", "").replace("UTC_TIMESTAMP(6)-INTERVAL 90 SECOND", "10")
                counts.append(str(db.execute(check).fetchone()[0]))
            else:
                counts.append("0")
        return "\n".join(counts).encode()

    native.sql = read
    with pytest.raises(ReleaseError, match="SCHEMA_WRITER_ACTIVITY_PRESENT"):
        native.assert_no_activity()
    actual = BACKEND_0040
    native.assert_no_activity()
    native.source_head = BACKEND_0040
    native.assert_no_activity()
    for mutation in (
        "UPDATE vm_power_controls SET operation_id=3",
        "UPDATE vm_power_controls SET wake_request_id=3",
        "UPDATE vm_power_controls SET idle_due_at=3",
        "UPDATE vm_power_controls SET capability_observed_at=20",
        "UPDATE vm_power_enrollments SET target_digest='other'",
        "UPDATE vm_power_enrollments SET environment_id=3",
        "UPDATE vm_power_enrollments SET exclusive=0",
        "DELETE FROM vm_power_enrollments",
    ):
        db.execute("SAVEPOINT fixture")
        db.execute(mutation)
        with pytest.raises(ReleaseError, match="SCHEMA_WRITER_ACTIVITY_PRESENT"):
            native.assert_no_activity()
        db.execute("ROLLBACK TO fixture")
        db.execute("RELEASE fixture")
    db.close()


def test_recovered_upgrade_checks_activity_against_actual_head():
    native = object.__new__(NativeSchemaTransition)
    native.source_head = BACKEND_0032
    native.target_head = BACKEND_0033
    actual_head = BACKEND_0032

    def read(sql):
        if sql == "SELECT version_num FROM alembic_version;":
            return actual_head.encode()
        checks = sql.strip(";").split(";")
        power_checks = [check for check in checks if "vm_power_" in check]
        assert bool(power_checks) == (actual_head == BACKEND_0033)
        return "\n".join("1" if check in power_checks else "0" for check in checks).encode()

    native.sql = read
    native.assert_no_activity()
    actual_head = BACKEND_0033
    with pytest.raises(ReleaseError, match="SCHEMA_WRITER_ACTIVITY_PRESENT"):
        native.assert_no_activity()


def test_new_power_configuration_must_start_empty():
    native = object.__new__(NativeSchemaTransition)
    native.sql = lambda sql: b"0\n0\n0\n0\n"
    native.assert_empty_power_state()
    native.sql = lambda sql: b"0\n1\n0\n0\n"
    with pytest.raises(ReleaseError, match="SCHEMA_VM_POWER_INITIAL_STATE_INVALID"):
        native.assert_empty_power_state()


@pytest.mark.parametrize("kind", ["power", "snapshot", "capacity"])
@pytest.mark.parametrize("drift", [None, "columns", "indexes", "parents", "table"])
def test_native_power_layout_compares_migration_metadata(kind, drift):
    from app.workspaces.capacity import CapacityNode, CapacitySample, PowerEnrollment

    snapshot = kind == "snapshot"
    capacity = kind == "capacity"
    models = (VmSnapshotCapability, VmSnapshotOperation) if snapshot else (
        VmPowerPolicy, VmPowerControl, VmPowerOperation, WorkspaceWakeRequest
    )
    if capacity:
        models = (CapacityNode, CapacitySample, PowerEnrollment)
    inspector = Inspector()
    tables, columns, indexes, parents = [], [], [], []
    for model in models:
        table = model.__table__.name
        tables.append(table)
        for c in inspector.get_columns(table):
            column_type = c["type"].compile(dialect=inspector.bind.dialect).lower()
            columns.append(
                [
                    table,
                    c["name"],
                    "int" if column_type == "integer" else column_type,
                    "YES" if c["nullable"] else "NO",
                    "<NULL>",
                ]
            )
        for i, col in enumerate(
            inspector.get_pk_constraint(table)["constrained_columns"], 1
        ):
            indexes.append([table, "PRIMARY", "0", str(i), col, ""])
        for idx in inspector.get_indexes(table):
            for i, col in enumerate(idx["column_names"], 1):
                indexes.append([table, idx["name"], "1", str(i), col, ""])
        for idx in inspector.get_unique_constraints(table):
            for i, col in enumerate(idx["column_names"], 1):
                indexes.append([table, idx["name"], "0", str(i), col, ""])
        for fk in inspector.get_foreign_keys(table):
            parents.append(
                [
                    table,
                    fk["constrained_columns"][0],
                    fk["referred_table"],
                    "id",
                    "1",
                    "1",
                ]
            )
    if drift == "columns":
        columns.pop()
    elif drift == "indexes":
        indexes[-1][-1] = "4"
    elif drift == "parents":
        if capacity:
            parents.append(["vm_power_enrollments", "instance_id", "workspace_instances", "id", "1", "1"])
        else:
            parents[-1][-1] = "0"
    elif drift == "table":
        tables.pop()
    native = object.__new__(NativeSchemaTransition)
    fixtures = {
        "information_schema.TABLES": [[t] for t in tables],
        "information_schema.COLUMNS": columns,
        "information_schema.STATISTICS": indexes,
        "information_schema.KEY_COLUMN_USAGE": parents,
    }

    def read(query):
        table_name = {"power": "vm_power_operations", "snapshot": "vm_snapshot_operations",
                      "capacity": "vm_capacity_nodes"}[kind]
        assert table_name in query
        if capacity and "EXTRA<>''" in query:
            return b"0"
        (data,) = [rows for name, rows in fixtures.items() if name in query]
        return "\n".join("\t".join(r) for r in data).encode()

    native.sql = read
    validate = getattr(native, f"_validate_{kind}_layout")
    if drift:
        with pytest.raises(ReleaseError, match=f"VM_{kind.upper()}_SCHEMA_INVALID"):
            validate()
    else:
        validate()


def test_snapshot_upgrade_extends_actual_company_head_only():
    pre = {"backend": {"heads": [BACKEND_0034]}, "gateway": {"heads": [GATEWAY_0004]}}
    post = {"backend": {"heads": [BACKEND_0035]}, "gateway": {"heads": [GATEWAY_0004]}}
    assert fe010_schema_mode(pre, post, ["api"]) == "app_upgrade"
    require_schema_source_commit(BACKEND_0034, BACKEND_0035, "36e45aafb1f3f8cefd1203710529ea19fe6bb449")
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0034, BACKEND_0035, "0" * 40)
    native = object.__new__(NativeSchemaTransition)
    native.source_head, native.target_head = BACKEND_0034, BACKEND_0035
    assert native.data_projection_exclusions() == " AND TABLE_NAME NOT IN ('vm_snapshot_capabilities','vm_snapshot_operations')"
    native.source_head = BACKEND_0035
    assert not native.data_projection_exclusions()


def test_fleet_snapshot_upgrade_retains_original_snapshot_records():
    graph = {"revisions": {BACKEND_0034: None, BACKEND_0035: BACKEND_0034, BACKEND_0036: BACKEND_0035}}
    assert _migration_graph(graph, BACKEND_0034, BACKEND_0036)
    require_schema_source_commit(BACKEND_0034, BACKEND_0036, "36e45aafb1f3f8cefd1203710529ea19fe6bb449")
    graph["revisions"][BACKEND_0036] = BACKEND_0034
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_GRAPH_INVALID"):
        _migration_graph(graph, BACKEND_0034, BACKEND_0036)
    native = object.__new__(NativeSchemaTransition)
    native.source_head, native.target_head = BACKEND_0035, BACKEND_0036
    assert native.data_projection_exclusions() == " AND TABLE_NAME NOT IN ('vm_snapshot_scope_bindings')"
