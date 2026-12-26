"""Execute each complete embedded backend preflight without a database/network.

Only SQLAlchemy's external engine/reflection boundary is synthetic. All inline
imports, definitions, dependencies, entrypoint checks and error folding execute.
"""

import ast
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import re
import runpy
import subprocess
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from app.db.base import Base
from app.db.models import User  # noqa: F401 -- register the complete model metadata
from app.db.types import UUIDBinary

ROOT = Path(__file__).parents[2]
SCRIPT = "deploy/p2-003/scripts/fe012-21-contract-preflight.sh"
BROKEN_COMMIT = "83657ea51cf1af5de7d0de7e4a93334a681ca7bd"
BASE_COMMIT = "5685456b48573148df7ee5478423ceecd5265a56"
REVISION = "20261029_0027"
COLLABORATION_REVISION = "20261121_0028"
ASSET_LIST_REVISION = "20261124_0029"
ACCESS_GROUP_REVISION = "20261125_0030"
DOMAIN_SELF_SERVICE_REVISION = "20261126_0031"
CONSTANTS = ("BACKEND_SCHEMA_REVISIONS", "_ONBOARDING_COLUMNS", "_ONBOARDING_UNIQUES")


def consumers(source):
    blocks = re.findall(r"<<'PY'\r?\n(.*?)^PY\r?$", source, re.M | re.S)
    blocks = [
        block for block in blocks if "def require_backend_control_schema(" in block
    ]
    assert len(blocks) == 2
    return dict(zip(("host", "service"), blocks, strict=True))


def git_source(commit, path=SCRIPT):
    return subprocess.check_output(
        ["git", "-C", str(ROOT), "show", commit + ":" + path]
    ).decode("utf-8")


def reflected_type(kind):
    if isinstance(kind, UUIDBinary) or (
        isinstance(kind, sa.types.TypeDecorator) and isinstance(kind.impl, sa.types.BINARY)
    ):
        return mysql.BINARY(16)
    if isinstance(kind, sa.Enum):
        return mysql.ENUM(*kind.enums)
    if isinstance(kind, sa.Boolean):
        return mysql.TINYINT(display_width=1)
    if isinstance(kind, sa.BigInteger):
        return mysql.BIGINT()
    if isinstance(kind, sa.Integer):
        return mysql.INTEGER()
    if isinstance(kind, sa.Text):
        return mysql.TEXT()
    if isinstance(kind, sa.String):
        return mysql.VARCHAR(kind.length)
    if isinstance(kind, sa.JSON):
        return mysql.JSON()
    return deepcopy(kind)


class Inspector:
    """MySQL reflection shapes from independently declared application models."""

    def __init__(self, tables=None, *, revision=REVISION):
        self.bind = SimpleNamespace(dialect=mysql.dialect())
        self.tables = tables if tables is not None else Base.metadata.tables
        self.columns = {}
        self.visited = set()
        for name, table in self.tables.items():
            self.columns[name] = [
                {
                    "name": column.name,
                    "type": reflected_type(column.type),
                    "nullable": column.nullable,
                    "default": str(
                        column.server_default.arg.compile(dialect=mysql.dialect())
                    )
                    if column.server_default is not None
                    and hasattr(column.server_default.arg, "compile")
                    else str(column.server_default.arg)
                    if column.server_default is not None
                    else None,
                }
                for column in table.columns
                if revision in {"20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"} or column.name not in {"vm_power_enabled", "vm_power_revision"}
                if (
                    name != "ldap_identity_states"
                    or column.name != "self_enrolled_at"
                    or revision in {DOMAIN_SELF_SERVICE_REVISION, "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}
                )
            ]
        self.missing_unique = False

    def has_table(self, name):
        self.visited.add(name)
        return name in self.columns

    def get_columns(self, name):
        return self.columns[name]

    def get_pk_constraint(self, name):
        return {"constrained_columns": [c.name for c in self.tables[name].primary_key]}

    def get_indexes(self, name):
        return [
            {
                "name": index.name,
                "column_names": [c.name for c in index.columns],
                "unique": index.unique,
            }
            for index in self.tables[name].indexes
        ]

    def get_unique_constraints(self, name):
        values = [
            {"name": item.name, "column_names": [c.name for c in item.columns]}
            for item in self.tables[name].constraints
            if isinstance(item, sa.UniqueConstraint)
        ]
        if self.missing_unique and name == "resource_onboarding_operations":
            values = [
                v
                for v in values
                if v["column_names"] != ["actor_user_id", "operation_key"]
            ]
        return values

    def get_foreign_keys(self, name):
        return [
            {
                "constrained_columns": [e.parent.name for e in item.elements],
                "referred_table": item.referred_table.name,
                "referred_columns": [e.column.name for e in item.elements],
                "options": {"ondelete": item.ondelete},
            }
            for item in self.tables[name].foreign_key_constraints
        ]

    def get_table_options(self, name):
        return {"mysql_engine": "InnoDB", "mysql_collate": "utf8mb4_0900_ai_ci"}


class Rows:
    def __init__(self, values):
        self.values = values

    def scalar_one(self):
        assert len(self.values) == 1
        return self.values[0]

    def scalars(self):
        return self

    def mappings(self):
        return self

    def all(self):
        return self.values

    def __iter__(self):
        return iter(self.values)


class Connection:
    def __init__(self):
        self.queries = []
        self.revision = REVISION
        self.fence = {
            "scope": "GLOBAL",
            "holder_operation_id": None,
            "generation": 0,
            "phase": "IDLE",
        }

    def execute(self, statement, parameters=None):
        assert parameters is None
        query = str(statement)
        self.queries.append(query)
        if query == "SELECT version_num FROM alembic_version":
            return Rows([self.revision])
        if query == "SELECT COUNT(*) FROM proxmox_refresh_control WHERE id=1":
            return Rows([1])
        if query == "SELECT id FROM auth_admin_guard":
            return Rows([1])
        if (
            query
            == "SELECT scope, holder_operation_id, generation, phase FROM guacamole_maintenance_fence"
        ):
            return Rows([self.fence])
        if query in {
            "SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE status IN ('UNKNOWN','MANUAL_HOLD')",
            "SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL AND (connect_event_id IS NULL OR connection_id IS NULL OR launch_reference IS NULL OR ticket_digest IS NULL OR browser_session_digest IS NULL)",
            "SELECT COUNT(*) FROM workspace_leases WHERE status = 'RELEASING' AND (release_generation IS NULL OR release_binding_fingerprint IS NULL)",
            "SELECT COUNT(*) FROM gateway_event_outbox WHERE event_type IN ('connect','disconnect') AND (ticket_digest IS NULL OR browser_session_digest IS NULL)",
        }:
            return Rows([0])
        raise AssertionError("Unexpected synthetic SQL statement: " + query)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def execute_consumer(
    source, mode, tmp_path, monkeypatch, *, inspector=None, connection=None, role="backend"
):
    inspector = inspector or Inspector()
    connection = connection or Connection()
    urls = []

    def create_engine(url, **kwargs):
        assert url == "synthetic://no-driver-or-socket" and kwargs == {
            "pool_pre_ping": True
        }
        urls.append(url)
        return SimpleNamespace(begin=lambda: connection)

    monkeypatch.setattr(sa, "create_engine", create_engine)
    monkeypatch.setattr(
        sa,
        "inspect",
        lambda value: (
            inspector if value is connection else pytest.fail("unexpected inspector")
        ),
    )
    monkeypatch.delenv("GATEWAY_DATABASE_URL", raising=False)
    monkeypatch.delenv("APP_DATABASE_URL", raising=False)
    role_url = "APP_DATABASE_URL" if role == "backend" else "GATEWAY_DATABASE_URL"
    monkeypatch.setenv(role_url, "synthetic://no-driver-or-socket")
    monkeypatch.setenv("APP_LDAP_ENABLED", "false")
    monkeypatch.setenv("FE012_21_HOST_ROLE", role)
    monkeypatch.setenv("FE012_21_HOST_DATABASE_URL", "synthetic://no-driver-or-socket")
    monkeypatch.setenv("FE012_21_PREFLIGHT_MODE", "SERVICE")
    marker = tmp_path / "schema.ready"
    monkeypatch.setenv("FE012_21_PREFLIGHT_MARKER", str(marker))
    stdout, stderr, namespace = (
        StringIO(),
        StringIO(),
        {"__name__": "complete_synthetic_consumer"},
    )
    code = 0
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            exec(
                compile(consumers(source)[mode], SCRIPT + ":" + mode, "exec"), namespace
            )
        except SystemExit as exc:
            code = exc.code
    assert urls == ["synthetic://no-driver-or-socket"]
    return (
        code,
        stdout.getvalue(),
        stderr.getvalue(),
        namespace,
        inspector,
        connection,
        marker,
    )


@pytest.mark.parametrize("mode", ["host", "service"])
def test_complete_backend27_consumers_pass_with_ldap_off(mode, tmp_path, monkeypatch):
    result = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"), mode, tmp_path, monkeypatch
    )
    code, stdout, stderr, namespace, inspector, connection, marker = result
    assert code == 0 and not stderr, stderr
    assert {
        "proxmox_refresh_control",
        "audit_logs",
        "resource_onboarding_operations",
        "guacamole_maintenance_fence",
        "ldap_identity_states",
        "ldap_source_limits",
        "auth_admin_guard",
    } <= inspector.visited
    assert "SELECT id FROM auth_admin_guard" in connection.queries
    if mode == "service":
        assert "FE012_21_PREFLIGHT=PASS MODE=SERVICE" in stdout
        assert marker.read_text(encoding="ascii") == "FE012_21_SCHEMA_READY_V1\n"
    else:
        assert not marker.exists()


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize("drift", ["none", "missing_witness", "wrong_default", "old_head"])
def test_complete_backend28_consumer_validates_collaboration_schema(mode, drift, tmp_path, monkeypatch):
    inspector, connection = Inspector(), Connection()
    connection.revision = REVISION if drift == "old_head" else COLLABORATION_REVISION
    monkeypatch.setenv("APP_COLLABORATION_ENABLED", "true")
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    if drift == "missing_witness":
        inspector.columns["workspace_collaborations"] = [
            column for column in inspector.columns["workspace_collaborations"]
            if column["name"] != "close_witness_id"
        ]
    elif drift == "wrong_default":
        for column in inspector.columns["workspace_instances"]:
            if column["name"] == "collaboration_enabled":
                column["default"] = "1"
    code, _stdout, stderr, *_rest = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"), mode, tmp_path, monkeypatch,
        inspector=inspector, connection=connection,
    )
    if drift == "none":
        assert code == 0 and not stderr, stderr
    else:
        assert code == 1 and "REASON=COLLABORATION_SCHEMA_INVALID" in stderr


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize("drift", ["none", "missing_desktop_proof", "old_head"])
def test_complete_gateway04_consumer_validates_collaboration_schema(mode, drift, tmp_path, monkeypatch):
    model_types = runpy.run_path(str(ROOT / "gateway/app/models.py"))
    inspector = Inspector(model_types["Base"].metadata.tables)
    connection = Connection()
    connection.revision = "0003_fe01221_event_contract" if drift == "old_head" else "0004_fe010_collaboration"
    monkeypatch.setenv("GATEWAY_COLLABORATION_ENABLED", "true")
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    if drift == "missing_desktop_proof":
        inspector.columns["gateway_collaborations"] = [
            column for column in inspector.columns["gateway_collaborations"]
            if column["name"] != "desktop_retired"
        ]
    code, _stdout, stderr, *_rest = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"), mode, tmp_path, monkeypatch,
        inspector=inspector, connection=connection, role="gateway",
    )
    if drift == "none":
        assert code == 0 and not stderr, stderr
    else:
        assert code == 1 and "REASON=COLLABORATION_SCHEMA_INVALID" in stderr


@pytest.mark.parametrize("mode", ["host", "service"])
def test_original836_complete_consumers_reproduce_red(mode, tmp_path, monkeypatch):
    result = execute_consumer(git_source(BROKEN_COMMIT), mode, tmp_path, monkeypatch)
    code, stdout, stderr, namespace, inspector, connection, marker = result
    assert code == 1 and "REASON=SCHEMA_PREFLIGHT_UNAVAILABLE" in stderr
    assert not marker.exists() and not stdout
    assert not any(name in namespace for name in CONSTANTS)
    with pytest.raises(NameError, match="BACKEND_SCHEMA_REVISIONS"):
        namespace["require_backend_control_schema"](inspector, connection, REVISION)


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize(
    "drift",
    [
        "onboarding_column",
        "onboarding_unique",
        "fence",
        "ldap_column",
        "control_column",
        "event_index",
        "head",
    ],
)
def test_complete_consumers_still_reject_schema_drift(
    mode, drift, tmp_path, monkeypatch
):
    inspector, connection = Inspector(), Connection()
    if drift == "onboarding_column":
        inspector.columns["resource_onboarding_operations"].pop()
    elif drift == "onboarding_unique":
        inspector.missing_unique = True
    elif drift == "fence":
        connection.fence["generation"] = -1
    elif drift == "ldap_column":
        inspector.columns["ldap_identity_states"].pop()
    elif drift == "control_column":
        inspector.columns["proxmox_refresh_control"] = [
            c
            for c in inspector.columns["proxmox_refresh_control"]
            if c["name"] != "enabled"
        ]
    elif drift == "event_index":
        original = inspector.get_indexes
        inspector.get_indexes = lambda name: [
            i
            for i in original(name)
            if i["name"] != "ix_remote_sessions_remote_event_identity"
        ]
    else:
        connection.revision = "20261019_0026"
    result = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"),
        mode,
        tmp_path,
        monkeypatch,
        inspector=inspector,
        connection=connection,
    )
    code, stdout, stderr, _, _, _, marker = result
    reason = {
        "ldap_column": "SCHEMA_PREFLIGHT_UNAVAILABLE",
        "event_index": "SCHEMA_INDEX_INVALID",
        "head": "ALEMBIC_HEAD_MISMATCH",
    }.get(drift, "CONTROL_SCHEMA_UNAVAILABLE")
    assert code == 1 and "REASON=" + reason in stderr
    assert not stdout and not marker.exists()


def schema_definitions(source):
    module = ast.parse(source)
    definitions = {
        node.name: ast.dump(node, include_attributes=False)
        for node in module.body
        if isinstance(node, ast.FunctionDef)
    }
    constants = {}
    for node in module.body:
        if not isinstance(node, ast.Assign) or not isinstance(
            node.targets[0], ast.Name
        ):
            continue
        name = node.targets[0].id
        if name in CONSTANTS:
            value = node.value
            constants[name] = (
                frozenset(ast.literal_eval(value.args[0]))
                if isinstance(value, ast.Call)
                else ast.literal_eval(value)
            )
    return definitions, constants


def test_both_full_definition_sets_match_current_backend_and_original_onboarding():
    blocks = consumers((ROOT / SCRIPT).read_text(encoding="utf-8"))
    host, service = [schema_definitions(block) for block in blocks.values()]
    assert host == service
    _, backend = schema_definitions(
        (ROOT / "backend/app/proxmox/schema_contract.py").read_text(encoding="utf-8")
    )
    _, original = schema_definitions(consumers(git_source(BASE_COMMIT))["host"])
    assert host[1] == backend
    assert host[1]["BACKEND_SCHEMA_REVISIONS"] == frozenset({
        REVISION, COLLABORATION_REVISION, ASSET_LIST_REVISION, ACCESS_GROUP_REVISION,
        DOMAIN_SELF_SERVICE_REVISION, "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041",
    })
    for name in CONSTANTS[1:]:
        assert host[1][name] == original[name]


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize("drift", [None, "reservation", "missing_table"])
@pytest.mark.parametrize("revision", ["20261127_0035", "20261127_0036"])
def test_snapshot_schema_in_complete_consumers(mode, drift, revision, tmp_path, monkeypatch):
    from app.db.models import VmSnapshotOperation
    from app.integration_observation import BrowserCertificateObservation
    from app.workspaces.vm_power import VmPowerControl
    from app.workspaces.wake_request import WorkspaceWakeRequest

    assert all(m.__table__ is not None for m in (
        VmSnapshotOperation, BrowserCertificateObservation, VmPowerControl, WorkspaceWakeRequest,
    ))
    inspector, connection = Inspector(revision=revision), Connection()
    connection.revision = revision
    if drift == "missing_table":
        inspector.columns.pop("vm_snapshot_capabilities")
    if drift == "reservation":
        original = inspector.get_unique_constraints
        monkeypatch.setattr(inspector, "get_unique_constraints",
                            lambda table: [] if table == "vm_snapshot_operations" else original(table))
    code, _, stderr, *_ = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"), mode, tmp_path, monkeypatch,
        inspector=inspector, connection=connection,
    )
    if drift:
        assert code == 1 and "VM_SNAPSHOT_SCHEMA_INVALID" in stderr
    else:
        assert code == 0 and not stderr, stderr


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize("drift", [False, True])
def test_complete_business_settings_schema_consumers(mode, drift, tmp_path, monkeypatch):
    from app.integration_observation import BrowserCertificateObservation

    assert BrowserCertificateObservation.__tablename__ == "browser_certificate_observations"
    inspector, connection = Inspector(revision="20261126_0032"), Connection()
    connection.revision = "20261126_0032"
    monkeypatch.setenv("APP_COLLABORATION_ENABLED", "true")
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    if drift:
        inspector.columns["workspace_duration_policy"].pop()
    code, _, stderr, *_ = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"), mode, tmp_path, monkeypatch,
        inspector=inspector, connection=connection,
    )
    if drift:
        assert code == 1 and "SETTINGS_SCHEMA_INVALID" in stderr
    else:
        assert code == 0 and not stderr, stderr


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize("drift", ["none", "power_column", "retained_settings", "index", "fk"])
@pytest.mark.parametrize("revision", ["20261127_0033", "20261127_0034"])
def test_complete_power_consumers(mode, drift, revision, tmp_path, monkeypatch):
    from app.integration_observation import BrowserCertificateObservation
    from app.workspaces.vm_power import VmPowerControl
    from app.workspaces.wake_request import WorkspaceWakeRequest

    assert all(model.__table__ is not None for model in (
        BrowserCertificateObservation, VmPowerControl, WorkspaceWakeRequest,
    ))
    inspector, connection = Inspector(revision=revision), Connection()
    connection.revision = revision
    monkeypatch.setenv("APP_COLLABORATION_ENABLED", "true")
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    if drift == "power_column":
        inspector.columns["vm_power_controls"].pop()
    elif drift == "retained_settings":
        inspector.columns.pop("workspace_duration_policy")
    elif drift == "index":
        original = inspector.get_indexes
        monkeypatch.setattr(inspector, "get_indexes", lambda t: [] if t == "vm_power_controls" else original(t))
    elif drift == "fk":
        original = inspector.get_foreign_keys
        monkeypatch.setattr(inspector, "get_foreign_keys", lambda t: [] if t == "workspace_wake_requests" else original(t))
    code, _, stderr, *_ = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"), mode, tmp_path, monkeypatch,
        inspector=inspector, connection=connection,
    )
    if drift == "none":
        assert code == 0 and not stderr, stderr
    else:
        expected = "SETTINGS_SCHEMA_INVALID" if drift == "retained_settings" else "VM_POWER_SCHEMA_INVALID"
        assert code == 1 and expected in stderr, stderr


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize("missing_table", [False, True])
@pytest.mark.parametrize(
    "revision", [ASSET_LIST_REVISION, ACCESS_GROUP_REVISION, DOMAIN_SELF_SERVICE_REVISION]
)
def test_asset_list_revision_requires_the_membership_table(mode, missing_table, revision, tmp_path, monkeypatch):
    inspector, connection = Inspector(revision=revision), Connection()
    connection.revision = revision
    monkeypatch.setenv("APP_COLLABORATION_ENABLED", "true")
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    if missing_table:
        inspector.columns.pop("remote_environment_assets")
    code, _, stderr, *_ = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"), mode, tmp_path, monkeypatch,
        inspector=inspector, connection=connection,
    )
    if missing_table:
        assert code == 1 and "ASSET_LIST_SCHEMA_INVALID" in stderr
    else:
        assert code == 0 and not stderr, stderr


@pytest.mark.parametrize("mode", ["host", "service"])
@pytest.mark.parametrize(
    "drift",
    ["none", "missing", "wrong_precision", "not_nullable", "unexpected_default", "wrong_head"],
)
def test_complete_backend31_consumers_validate_admission_provenance(
    mode, drift, tmp_path, monkeypatch
):
    inspector = Inspector(revision=DOMAIN_SELF_SERVICE_REVISION)
    connection = Connection()
    connection.revision = (
        ACCESS_GROUP_REVISION if drift == "wrong_head" else DOMAIN_SELF_SERVICE_REVISION
    )
    monkeypatch.setenv("APP_COLLABORATION_ENABLED", "true")
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    columns = inspector.columns["ldap_identity_states"]
    marker = next(column for column in columns if column["name"] == "self_enrolled_at")
    if drift == "missing":
        columns.remove(marker)
    elif drift == "wrong_precision":
        marker["type"] = mysql.DATETIME(fsp=3)
    elif drift == "not_nullable":
        marker["nullable"] = False
    elif drift == "unexpected_default":
        marker["default"] = "CURRENT_TIMESTAMP(6)"
    code, stdout, stderr, _, _, _, marker_file = execute_consumer(
        (ROOT / SCRIPT).read_text(encoding="utf-8"),
        mode,
        tmp_path,
        monkeypatch,
        inspector=inspector,
        connection=connection,
    )
    if drift == "none":
        assert code == 0 and not stderr, stderr
        assert marker_file.exists() is (mode == "service")
    else:
        assert code == 1 and "REASON=SCHEMA_PREFLIGHT_UNAVAILABLE" in stderr
        assert not stdout and not marker_file.exists()
