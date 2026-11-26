"""Read-only metadata and authorization proof gates for the 0030 cutover."""

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.application import RuntimeApplication
from runtime_release.config import HOSPITAL_ACCESS_KEY, HOSPITAL_ACCESS_ROLE_KEYS
from runtime_release.core import ReleaseError
from runtime_release.schema_native import NativeSchemaTransition
from runtime_release.schema_transition import fe010_schema_mode, require_hospital_access_transition
from runtime_release.schema_versions import (
    BACKEND_0029, BACKEND_0030, BACKEND_0031, DOMAIN_SELF_SERVICE_SOURCE_COMMIT, GATEWAY_0004,
    require_schema_source_commit, spec_schema_pair,
)


def test_scoped_hospital_access_cannot_activate_during_ddl_or_be_unwound():
    on = {HOSPITAL_ACCESS_KEY: "true"}
    assert not require_hospital_access_transition(BACKEND_0029, BACKEND_0030, {}, {})
    assert require_hospital_access_transition(BACKEND_0030, BACKEND_0030, {}, on)
    assert not require_hospital_access_transition(BACKEND_0030, BACKEND_0030, on, on)
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_MUST_BE_STAGED"):
        require_hospital_access_transition(BACKEND_0029, BACKEND_0030, {}, on)
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_DOWNGRADE_FORBIDDEN"):
        require_hospital_access_transition(BACKEND_0030, BACKEND_0030, on, {})
    source = SimpleNamespace(values=on)
    target = SimpleNamespace(values={})
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_DOWNGRADE_FORBIDDEN"):
        RuntimeApplication._require_hospital_access_policy(source, target, deploy=True)
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_COORDINATED_SWITCH_REQUIRED"):
        RuntimeApplication._require_hospital_access_policy(target, source)

    previous = {"backend": {"heads": [BACKEND_0029]}, "gateway": {"heads": [GATEWAY_0004]}}
    current = {**previous, "backend": {"heads": [BACKEND_0030]}}
    assert fe010_schema_mode(current, current, ("api",)) == "retained_rollback"
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        fe010_schema_mode(current, previous, ("api",))


def test_domain_self_service_migration_retains_active_scope_and_stages_admission():
    on = {HOSPITAL_ACCESS_KEY: "true"}
    app_upgrade = {
        "version": 2, "mode": "app_upgrade",
        "source": {"head": BACKEND_0030}, "target": {"head": BACKEND_0031},
        "gateway": {"source": {"head": GATEWAY_0004}, "target": {"head": GATEWAY_0004}},
    }
    assert spec_schema_pair(app_upgrade) == (BACKEND_0030, BACKEND_0031)
    source = {"backend": {"heads": [BACKEND_0030]}, "gateway": {"heads": [GATEWAY_0004]}}
    target = {**source, "backend": {"heads": [BACKEND_0031]}}
    assert fe010_schema_mode(source, target, ("api",)) == "app_upgrade"
    assert fe010_schema_mode(target, target, ("api",)) == "retained_rollback"
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        fe010_schema_mode(target, source, ("api",))
    assert not require_hospital_access_transition(BACKEND_0030, BACKEND_0031, on, on)
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_MUST_BE_STAGED"):
        require_hospital_access_transition(BACKEND_0030, BACKEND_0031, {}, {})
    with pytest.raises(ReleaseError, match="SCHEMA_DOMAIN_SELF_SERVICE_MUST_BE_STAGED"):
        require_hospital_access_transition(
            BACKEND_0030, BACKEND_0031, on, {**on, "APP_LDAP_SELF_SERVICE_ENABLED": "true"}
        )
    require_schema_source_commit(BACKEND_0030, BACKEND_0031, DOMAIN_SELF_SERVICE_SOURCE_COMMIT)
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0030, BACKEND_0031, "0" * 40)


def test_domain_self_service_upgrade_preserves_all_existing_columns_and_checks_only_new_marker():
    native = object.__new__(NativeSchemaTransition)
    native.source_head, native.target_head = BACKEND_0030, BACKEND_0031
    assert native.data_projection_exclusions() == (
        " AND NOT (TABLE_NAME='ldap_identity_states' AND COLUMN_NAME='admission_group_guid')"
    )
    native.sql = lambda query: b"0"
    native.assert_empty_domain_admission()
    native.sql = lambda query: b"1"
    with pytest.raises(ReleaseError, match="SCHEMA_DOMAIN_ADMISSION_INITIAL_STATE_INVALID"):
        native.assert_empty_domain_admission()


def test_fresh_domain_schema_stages_hospital_access_before_admission():
    access = {HOSPITAL_ACCESS_KEY: "true"}
    admission = {"APP_LDAP_SELF_SERVICE_ENABLED": "true"}
    assert require_hospital_access_transition(BACKEND_0031, BACKEND_0031, {}, access)
    for source, target in ((admission, access), ({}, {**access, **admission})):
        with pytest.raises(ReleaseError, match="SCHEMA_DOMAIN_SELF_SERVICE_MUST_BE_STAGED"):
            require_hospital_access_transition(BACKEND_0031, BACKEND_0031, source, target)
    for source, target in ((access, {**access, **admission}), ({**access, **admission}, access)):
        assert not require_hospital_access_transition(BACKEND_0031, BACKEND_0031, source, target)
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_DOWNGRADE_FORBIDDEN"):
        require_hospital_access_transition(BACKEND_0031, BACKEND_0031, access, {})


@pytest.mark.parametrize("drift_role", [None, *HOSPITAL_ACCESS_ROLE_KEYS])
def test_scope_on_source_reads_all_actual_role_values(drift_role):
    native = object.__new__(NativeSchemaTransition)
    native.values = {HOSPITAL_ACCESS_KEY: "true"}
    native.service = lambda role: {"Config": {"Env": [
        f"{HOSPITAL_ACCESS_ROLE_KEYS[role]}=" + ("false" if role == drift_role else "true")
    ]}}
    if drift_role is None:
        native.assert_hospital_access_source()
    else:
        with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_SOURCE_CHANGED"):
            native.assert_hospital_access_source()


@pytest.mark.parametrize("drift", [None, "member", "grant", "disabled", "digest", "duplicate_audit"])
def test_activation_uses_exact_migrated_scope_and_one_audited_snapshot(drift):
    user, hospital = UUID(int=11), UUID(int=12)
    snapshot = {"schema": "remote-ops-legacy-hospital-access-v1", "user_ids": [str(user)],
                "hospital_ids": [str(hospital)]}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
    expected = {"snapshot_sha256": digest, "operator_count": 1, "hospital_count": 1}
    name_key = hashlib.sha256("迁移前运维访问范围".encode()).hexdigest()
    receipt = expected if drift != "digest" else {**expected, "snapshot_sha256": "0" * 64}
    rows = [
        f"user\t{user.hex}", f"hospital\t{hospital.hex}",
        f"group\t{name_key}:" + ("0" if drift == "disabled" else "1"),
        f"member\t{UUID(int=99).hex if drift == 'member' else user.hex}",
        "grant\t" + ("INVALID" if drift == "grant" else hospital.hex),
        "audit\t" + json.dumps(receipt),
    ]
    if drift == "duplicate_audit":
        rows.append(rows[-1])
    queries = []
    native = object.__new__(NativeSchemaTransition)

    def sql(query):
        queries.append(query)
        return "\n".join(rows).encode()

    native.sql = sql
    if drift is None:
        assert native.hospital_access_baseline() == expected
    else:
        with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_BASELINE_"):
            native.hospital_access_baseline()
    assert len(queries) == 1 and "UNION ALL" in queries[0]


def test_only_the_three_additive_tables_are_excluded_before_initial_upgrade():
    native = object.__new__(NativeSchemaTransition)
    native.source_head, native.target_head = BACKEND_0029, BACKEND_0030
    assert native.data_projection_exclusions() == (
        " AND TABLE_NAME NOT IN ('access_groups','access_group_memberships','hospital_access_grants')"
    )
    native.source_head = BACKEND_0030
    assert native.data_projection_exclusions() == ""


def test_initial_scope_rows_must_be_empty_and_rechecked_before_writer_start():
    native = object.__new__(NativeSchemaTransition)
    native.source_head, native.target_head = BACKEND_0029, BACKEND_0030
    native.spec = {"version": 2}
    native.assert_objects = lambda baseline: None
    native.data_digest = lambda: "preserved application data"
    native.gateway = lambda: SimpleNamespace(data_digest=lambda: "preserved gateway data")
    native.schema = lambda: {"head": BACKEND_0030}
    native.sql = lambda query: b"0\n0\n1\n"
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_INITIAL_STATE_INVALID"):
        native.assert_data({"data": "preserved application data", "gateway_data": "preserved gateway data"})


@pytest.mark.parametrize("mutation", [None, "column", "foreign_key", "primary_index", "check", "disabled_check"])
def test_native_0030_structure_rejects_schema_drift(mutation):
    # MySQL 8.4 metadata forms observed from the disposable migrated database.
    timestamp = "datetime(6)\tNO\tCURRENT_TIMESTAMP(6)"
    binary = "binary(16)\tNO\t<NULL>"
    columns_by_table = {
        "access_groups": [f"id\t{binary}", "name\tvarchar(120)\tNO\t<NULL>",
                          "name_key\tvarchar(64)\tNO\t<NULL>", "description\tvarchar(500)\tYES\t<NULL>",
                          "enabled\ttinyint(1)\tNO\t1", f"created_at\t{timestamp}", f"updated_at\t{timestamp}"],
        "access_group_memberships": [f"group_id\t{binary}", f"user_id\t{binary}", f"created_at\t{timestamp}"],
        "hospital_access_grants": [f"id\t{binary}", f"hospital_id\t{binary}",
                                    "user_id\tbinary(16)\tYES\t<NULL>", "group_id\tbinary(16)\tYES\t<NULL>",
                                    "starts_at\tdatetime(6)\tYES\t<NULL>", "expires_at\tdatetime(6)\tYES\t<NULL>",
                                    f"created_at\t{timestamp}"],
    }
    constraints = {
        "information_schema.TABLES": "\n".join(columns_by_table),
        "information_schema.COLUMNS": "\n".join(
            table + "\t" + column for table, columns in columns_by_table.items() for column in columns
        ),
        "information_schema.STATISTICS": "\n".join([
            "access_groups\tPRIMARY\t0\t1\tid\t<NULL>",
            "access_groups\tuq_access_groups_name_key\t0\t1\tname_key\t<NULL>",
            "access_group_memberships\tPRIMARY\t0\t1\tgroup_id\t<NULL>",
            "access_group_memberships\tPRIMARY\t0\t2\tuser_id\t<NULL>",
            "access_group_memberships\tix_access_group_memberships_user_group\t1\t1\tuser_id\t<NULL>",
            "access_group_memberships\tix_access_group_memberships_user_group\t1\t2\tgroup_id\t<NULL>",
            "hospital_access_grants\tPRIMARY\t0\t1\tid\t<NULL>",
            "hospital_access_grants\tuq_hospital_access_grants_user_hospital\t0\t1\tuser_id\t<NULL>",
            "hospital_access_grants\tuq_hospital_access_grants_user_hospital\t0\t2\thospital_id\t<NULL>",
            "hospital_access_grants\tuq_hospital_access_grants_group_hospital\t0\t1\tgroup_id\t<NULL>",
            "hospital_access_grants\tuq_hospital_access_grants_group_hospital\t0\t2\thospital_id\t<NULL>",
            "hospital_access_grants\tix_hospital_access_grants_hospital\t1\t1\thospital_id\t<NULL>",
        ]),
        "information_schema.KEY_COLUMN_USAGE": "\n".join([
            "access_group_memberships\tfk_access_group_memberships_group\tgroup_id\taccess_groups\tid\t1\t1",
            "access_group_memberships\tfk_access_group_memberships_user\tuser_id\tusers\tid\t1\t1",
            "hospital_access_grants\tfk_hospital_access_grants_hospital\thospital_id\thospitals\tid\t1\t1",
            "hospital_access_grants\tfk_hospital_access_grants_user\tuser_id\tusers\tid\t1\t1",
            "hospital_access_grants\tfk_hospital_access_grants_group\tgroup_id\taccess_groups\tid\t1\t1",
        ]),
        "information_schema.TABLE_CONSTRAINTS": (
            "hospital_access_grants\tck_hospital_access_grants_principal\tYES\t"
            "(((`user_id` is not null) and (`group_id` is null)) or ((`user_id` is null) and (`group_id` is not null)))\n"
            "hospital_access_grants\tck_hospital_access_grants_window\tYES\t"
            "((`starts_at` is null) or (`expires_at` is null) or (`starts_at` < `expires_at`))"
        ),
    }
    drifts = {
        "column": ("COLUMNS", "name_key\tvarchar(64)", "name_key\tvarchar(120)"),
        "foreign_key": ("KEY_COLUMN_USAGE", "hospitals\tid\t1\t1", "hospitals\tid\t1\t0"),
        "primary_index": ("STATISTICS", "PRIMARY\t0\t2\tuser_id", "PRIMARY\t0\t1\tuser_id"),
        "check": ("TABLE_CONSTRAINTS", "`starts_at` < `expires_at`", "`starts_at` <= `expires_at`"),
        "disabled_check": ("TABLE_CONSTRAINTS", "\tYES\t", "\tNO\t"),
    }
    if mutation:
        name, old, new = drifts[mutation]
        key = "information_schema." + name
        constraints[key] = constraints[key].replace(old, new)
    native = object.__new__(NativeSchemaTransition)
    native.sql = lambda query: next(value.encode() for key, value in constraints.items() if key + " " in query)
    if mutation:
        with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_LAYOUT_INVALID"):
            native._validate_hospital_access_layout()
    else:
        native._validate_hospital_access_layout()
