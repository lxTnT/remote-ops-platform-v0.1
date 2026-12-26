"""Release admission, retained data and both full embedded app preflights for 0037."""

import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from test_ldap_full_schema_consumers import (
    Connection,
    Inspector,
    ROOT,
    SCRIPT,
    execute_consumer,
)

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release import application, c2_producer, material
from runtime_release.core import ReleaseError
from runtime_release.schema_native import NativeSchemaTransition
from runtime_release.schema_transition import _migration_graph, fe010_schema_mode
from runtime_release.schema_versions import (
    BACKEND_0035,
    BACKEND_0036,
    BACKEND_0037,
    BACKEND_0038,
    BACKEND_0039,
    BACKEND_0040,
    BACKEND_0041,
    GATEWAY_0003,
    GATEWAY_0004,
    require_schema_source_commit,
    spec_schema_pair,
)

COMPANY_SOURCE = "359472e5e2a6c890d0f822192e14206b5b6f9a39"


def heads(head, gateway=GATEWAY_0004):
    return {"backend": {"heads": [head]}, "gateway": {"heads": [gateway]}}


def specification(old, new, mode, gateway=GATEWAY_0004):
    return {
        "version": 2,
        "mode": mode,
        "source": {"head": old},
        "target": {"head": new},
        "gateway": {"source": {"head": gateway}, "target": {"head": GATEWAY_0004}},
    }


def test_release_supports_only_qualified_named_rule_upgrade_and_same_head():
    source, target = heads(BACKEND_0036), heads(BACKEND_0037)
    assert fe010_schema_mode(source, target, ["api"]) == "app_upgrade"
    assert fe010_schema_mode(target, target, ["api"]) == "retained_rollback"
    for old, mode in (
        (BACKEND_0036, "app_upgrade"),
        (BACKEND_0037, "retained_rollback"),
    ):
        assert spec_schema_pair(specification(old, BACKEND_0037, mode)) == (
            old,
            BACKEND_0037,
        )
    for old, new in ((BACKEND_0035, BACKEND_0037), (BACKEND_0037, BACKEND_0036)):
        with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
            fe010_schema_mode(heads(old), heads(new), ["api"])
        with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
            spec_schema_pair(specification(old, new, "app_upgrade"))
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        spec_schema_pair(
            specification(BACKEND_0036, BACKEND_0037, "app_upgrade", GATEWAY_0003)
        )
    require_schema_source_commit(BACKEND_0036, BACKEND_0037, COMPANY_SOURCE)
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0036, BACKEND_0037, "1" * 40)


def test_release_material_derives_current_migration_graph():
    actual = {c["service"]: c for c in material._derive_db_schema_contract(ROOT)}
    assert actual["backend"]["heads"] == [BACKEND_0041]
    assert actual["backend"]["revisions"][BACKEND_0041] == BACKEND_0040
    assert _migration_graph(actual["backend"], BACKEND_0040, BACKEND_0041)
    assert fe010_schema_mode(heads(BACKEND_0040), heads(BACKEND_0041), ["api"]) == "app_upgrade"
    assert fe010_schema_mode(heads(BACKEND_0041), heads(BACKEND_0041), ["api"]) == "retained_rollback"
    require_schema_source_commit(BACKEND_0040, BACKEND_0041, "4120f870099d414906fedcf2499f287aaa75c9cb")
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0040, BACKEND_0041, "1" * 40)
    assert actual["gateway"]["heads"] == [GATEWAY_0004]
    assert actual["backend"]["revisions"][BACKEND_0037] == BACKEND_0036
    assert _migration_graph(actual["backend"], BACKEND_0036, BACKEND_0037)
    assert actual["backend"]["revisions"][BACKEND_0038] == BACKEND_0037
    assert _migration_graph(actual["backend"], BACKEND_0037, BACKEND_0038)
    assert actual["backend"]["revisions"][BACKEND_0039] == BACKEND_0038
    assert actual["backend"]["revisions"][BACKEND_0040] == BACKEND_0039
    assert _migration_graph(actual["backend"], BACKEND_0039, BACKEND_0040)
    assert _migration_graph(actual["backend"], BACKEND_0038, BACKEND_0039)


def test_capacity_requires_approved_source_and_retained_rollback():
    source, target = heads(BACKEND_0039), heads(BACKEND_0040)
    assert fe010_schema_mode(source, target, ["api"]) == "app_upgrade"
    assert fe010_schema_mode(target, target, ["api"]) == "retained_rollback"
    require_schema_source_commit(BACKEND_0039, BACKEND_0040, "fe8f36269811aa35f18091d90f3c62c0f1236e21")
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0039, BACKEND_0040, "1" * 40)
    for old, new in ((BACKEND_0038, BACKEND_0040), (BACKEND_0040, BACKEND_0039)):
        with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
            fe010_schema_mode(heads(old), heads(new), ["api"])
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        spec_schema_pair(specification(BACKEND_0039, BACKEND_0040, "app_upgrade", GATEWAY_0003))
    native = object.__new__(NativeSchemaTransition)
    native.source_head, native.target_head = BACKEND_0039, BACKEND_0040
    assert native.data_projection_exclusions() == (
        " AND TABLE_NAME NOT IN ('vm_capacity_nodes','vm_capacity_samples','vm_power_enrollments')"
    )
    native.source_head = BACKEND_0040
    assert native.data_projection_exclusions() == ""
    for raw in (b"1\n0\n0", b"0\n1\n0", b"0\n0\n1", b"0\n0"):
        native.sql = lambda query: raw
        with pytest.raises(ReleaseError, match="SCHEMA_CAPACITY_INITIAL_STATE_INVALID"):
            native.assert_empty_capacity_state()


def test_access_info_requires_approved_source_and_preserves_gateway():
    source, target = heads(BACKEND_0038), heads(BACKEND_0039)
    assert fe010_schema_mode(source, target, ["api"]) == "app_upgrade"
    assert fe010_schema_mode(target, target, ["api"]) == "retained_rollback"
    assert spec_schema_pair(specification(BACKEND_0038, BACKEND_0039, "app_upgrade")) == (
        BACKEND_0038, BACKEND_0039,
    )
    require_schema_source_commit(BACKEND_0038, BACKEND_0039, "e7bb874e1688962d20360afa53db33745d4e58fb")
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0038, BACKEND_0039, "1" * 40)
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        fe010_schema_mode(target, source, ["api"])
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        fe010_schema_mode(heads(BACKEND_0037), target, ["api"])



def test_lease_allocation_upgrade_preserves_gateway_head_and_source_scope():
    source, target = heads(BACKEND_0037), heads(BACKEND_0038)
    assert fe010_schema_mode(source, target, ["api"]) == "app_upgrade"
    assert fe010_schema_mode(target, target, ["api"]) == "retained_rollback"
    assert spec_schema_pair(specification(BACKEND_0037, BACKEND_0038, "app_upgrade")) == (
        BACKEND_0037, BACKEND_0038,
    )
    require_schema_source_commit(BACKEND_0037, BACKEND_0038, "d6e72ee70593dda1cfb3ac93b0517b4d277a70d4")
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0037, BACKEND_0038, "1" * 40)
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        fe010_schema_mode(target, source, ["api"])


def test_release_requires_graph_in_0037_material(monkeypatch, tmp_path):
    record = {
        "schema_version": 2,
        "layout": "flat-v2",
        "native_run_id": "fixture",
        "native_input_digest": "0" * 64,
        "source_manifest_digest": "0" * 64,
        "source_tree_digest": "0" * 64,
        "source_archive_digest": "0" * 64,
        "image_tag": "v0.45.0-rc.1",
        "image_manifest": {"path": "offline-images/MANIFEST.json", "count": 8},
        "required_db_schemas": [
            {
                "service": "backend",
                "heads": [BACKEND_0037],
                "migration_path": "backend/alembic/versions",
            }
        ],
    }
    monkeypatch.setattr(
        material,
        "resolve_layout",
        lambda *a, **kw: SimpleNamespace(
            source_commit=COMPANY_SOURCE, version_record=record
        ),
    )
    with pytest.raises(ReleaseError, match="VERSION_DB_SCHEMA_CONTRACT_INVALID"):
        material.verify_release(tmp_path)


@pytest.mark.parametrize("head", [BACKEND_0037, BACKEND_0039, BACKEND_0040])
def test_registration_prepare_accepts_named_rule_release(tmp_path, monkeypatch, head):
    new = heads(head)
    material_record = {
        "required_db_schemas": [dict(service=role, **val) for role, val in new.items()]
    }
    selected = SimpleNamespace(version_root=str(tmp_path), source_commit="a" * 40)
    catalog = tmp_path / "fixture.catalog"
    config = SimpleNamespace(
        source=selected,
        values={
            "COMPOSE_PROJECT_NAME": "fixture",
            "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH": str(catalog),
        },
        pve_host_mapping=None,
    )
    app = SimpleNamespace(
        store=SimpleNamespace(
            current=lambda: SimpleNamespace(revision="1"),
            read_revision=lambda revision: config,
        ),
        material_verifier=lambda root: SimpleNamespace(
            version_record=material_record, layout=selected
        ),
        version_root=tmp_path,
        environment="fixture",
    )
    monkeypatch.setattr(application, "_trusted_file", lambda path: None)
    monkeypatch.setattr(application, "_trusted_directory", lambda path: None)
    monkeypatch.setattr(c2_producer, "DockerSourceReader", lambda *args: None)
    monkeypatch.setattr(c2_producer, "produce", lambda **kwargs: kwargs["catalog_path"])
    assert (
        application.RuntimeApplication.registration_source_prepare(
            app,
            declarations=tmp_path / "decl",
            output=tmp_path / "result",
            state="ACTIVE",
        )
        == catalog
    )


def test_upgrade_projection_preserves_grant_identity_subject_hospital_and_exact_dates():
    schema = object.__new__(NativeSchemaTransition)
    schema.source_head, schema.target_head = BACKEND_0036, BACKEND_0037
    names = {
        "hospital_access_grants": (
            "id",
            "user_id",
            "group_id",
            "hospital_id",
            "starts_at",
            "expires_at",
            "created_at",
            "rule_id",
        ),
        "hospital_grant_rules": ("id", "name"),
        "access_groups": ("id", "enabled"),
        "access_group_memberships": ("user_id", "group_id"),
    }
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE columns (TABLE_NAME TEXT, COLUMN_NAME TEXT)")
        rows = {(t, c) for t, cols in names.items() for c in cols}
        db.executemany("INSERT INTO columns VALUES (?, ?)", rows)
        query = "SELECT TABLE_NAME, COLUMN_NAME FROM columns WHERE 1=1"
        expected = {
            row
            for row in rows
            if row[0] != "hospital_grant_rules" and row[1] != "rule_id"
        }
        assert set(db.execute(query + schema.data_projection_exclusions())) == expected
        schema.source_head = BACKEND_0037
        assert set(db.execute(query + schema.data_projection_exclusions())) == rows


@pytest.mark.parametrize("partial", [False, True])
def test_native_source_head_does_not_hide_partially_committed_parent(partial):
    native = object.__new__(NativeSchemaTransition)
    native.source_head, native.target_head = BACKEND_0036, BACKEND_0037
    checked = []
    for name in (
        "_validate_onboarding_schema",
        "_validate_ldap_schema",
        "_validate_fe010_layout",
        "_validate_asset_lists_layout",
        "_validate_hospital_access_layout",
        "_validate_settings_layout",
        "_validate_power_layout",
        "_validate_power_preferences",
        "_validate_snapshot_layout",
        "_validate_snapshot_scope",
    ):
        setattr(native, name, lambda *args, _name=name, **kwargs: checked.append(_name))

    def read(query):
        if query.startswith("SELECT version_num"):
            return (BACKEND_0036 + "\nvarchar(36)\tYES\t<NULL>").encode()
        assert (
            "information_schema.TABLES" in query
            and "TABLE_NAME='hospital_grant_rules'" in query
        )
        return b"1" if partial else b"0"

    native.sql = read
    if partial:
        with pytest.raises(
            ReleaseError, match="SCHEMA_GRANT_RULE_SOURCE_LAYOUT_CHANGED"
        ):
            native.schema()
    else:
        assert native.schema()["head"] == BACKEND_0036
    assert len(checked) == 10 and "_validate_snapshot_scope" in checked


class NamedRuleInspector(Inspector):
    default_schema_name = "synthetic"

    def get_check_constraints(self, table):
        return [
            {"name": c.name, "sqltext": str(c.sqltext)}
            for c in self.tables[table].constraints
            if isinstance(c, sa.CheckConstraint)
        ]


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize(("revision", "drift"), [
    *[(BACKEND_0037, drift) for drift in (None, "named_rule", "legacy_snapshot")],
    *[(BACKEND_0038, drift) for drift in (None, "named_rule", "legacy_snapshot", "allocation")],
    *[(BACKEND_0039, drift) for drift in (None, "named_rule", "legacy_snapshot", "allocation", "access_info")],
    *[(BACKEND_0040, drift) for drift in (None, "named_rule", "legacy_snapshot", "allocation", "access_info", "capacity", "primary")],
])
def test_complete_preflight_preserves_prior_checks(
    mode, revision, drift, tmp_path, monkeypatch
):
    # Register the same independently declared models used by earlier full consumers.
    from app.integration_observation import BrowserCertificateObservation
    from app.workspaces.capacity import CapacityNode, CapacitySample, PowerEnrollment
    from app.workspaces.vm_power import VmPowerControl
    from app.workspaces.wake_request import WorkspaceWakeRequest

    assert all(
        model.__table__ is not None
        for model in (
            BrowserCertificateObservation,
            CapacityNode,
            CapacitySample,
            PowerEnrollment,
            VmPowerControl,
            WorkspaceWakeRequest,
        )
    )
    inspector, connection = NamedRuleInspector(revision=revision), Connection()
    if drift == "capacity":
        del inspector.columns["vm_power_enrollments"]
    if drift == "primary":
        orig = inspector.get_pk_constraint
        monkeypatch.setattr(
            inspector, "get_pk_constraint",
            lambda table: ({"constrained_columns": ["bucket_at", "node"]}
                           if table == "vm_capacity_samples" else orig(table)),
        )
    if drift == "named_rule":
        inspector.columns["hospital_access_grants"] = [
            c
            for c in inspector.columns["hospital_access_grants"]
            if c["name"] != "rule_id"
        ]
    if drift == "legacy_snapshot":
        del inspector.columns["vm_snapshot_scope_bindings"]
    if drift == "access_info":
        inspector.columns["remote_environments"] = [
            c for c in inspector.columns["remote_environments"] if c["name"] != "bastion_name"
        ]
    if drift == "allocation":
        inspector.columns["workspace_leases"] = [
            c for c in inspector.columns["workspace_leases"] if c["name"] != "allocated_vm_name"
        ]
    connection.revision = revision
    monkeypatch.setenv("APP_COLLABORATION_ENABLED", "true")
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    code, stdout, stderr, _, _, _, marker = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"),
        mode,
        tmp_path,
        monkeypatch,
        inspector=inspector,
        connection=connection,
    )
    if drift:
        reason = {
            "named_rule": "HOSPITAL_GRANT_RULE_SCHEMA_INVALID",
            "legacy_snapshot": "VM_SNAPSHOT_SCOPE_SCHEMA_INVALID",
            "allocation": "LEASE_ALLOCATION_SCHEMA_INVALID",
            "access_info": "ACCESS_INFO_SCHEMA_INVALID",
            "capacity": "VM_CAPACITY_SCHEMA_INVALID",
            "primary": "VM_CAPACITY_SCHEMA_INVALID",
        }[drift]
        assert code == 1 and reason in stderr and not marker.exists(), (stdout, stderr)
    else:
        assert code == 0 and not stderr, (stdout, stderr)
        assert {
            "resource_onboarding_operations",
            "ldap_identity_states",
            "auth_admin_guard",
            "vm_power_controls",
            "vm_snapshot_operations",
            "vm_snapshot_scope_bindings",
            "hospital_grant_rules",
            "hospital_access_grants",
        } <= inspector.visited
        assert marker.exists() == (mode == "service")
        if revision == BACKEND_0040:
            assert {"vm_capacity_nodes", "vm_capacity_samples", "vm_power_enrollments"} <= inspector.visited
