from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, text, types
from sqlalchemy.dialects import mysql


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PREFLIGHT = (
    REPOSITORY_ROOT / "deploy" / "p2-003" / "scripts" / "fe012-21-contract-preflight.sh"
)

_COMPOSE_CONTRACTS = {
    "app-migrate": ("api", ["alembic", "upgrade", "head"]),
    "api": ("api", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]),
    "revoke-worker": ("api", ["remote-ops-guacamole-revoke-worker"]),
    "sync-worker": ("api", ["python", "-m", "app.tasks.feishu_sync_scheduler"]),
    "proxmox-refresh-worker": (
        "api",
        ["python", "-m", "app.tasks.proxmox_refresh_scheduler"],
    ),
    "gateway-migrate": ("gateway", ["alembic", "upgrade", "head"]),
    "gateway": (
        "gateway",
        ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"],
    ),
    "gateway-worker": ("gateway", ["python", "-m", "app.worker"]),
}


def _compose_validator_source() -> str:
    source = PREFLIGHT.read_text(encoding="utf-8")
    start = source.index("FE012_21_RENDERED_COMPOSE_CONFIG=")
    heredoc = "python3 - <<'PY'\n"
    start = source.index(heredoc, start) + len(heredoc)
    end = source.index("\nPY\n", start)
    return source[start:end]


def _compose_fixture(revision: str) -> tuple[dict[str, Any], list[dict[str, str]]]:
    images = {"api": "local/api:test", "gateway": "local/gateway:test"}
    services = {
        name: {
            "entrypoint": None,
            "command": command,
            "environment": {
                "EVENT_CONTRACT_VERSION": "v1",
                "FE012_21_EVENT_CONTRACT_VERSION": "v1",
                "FE012_21_EVENT_CAPABILITIES": "v1,receipt,manual_hold",
            },
            "image": images[family],
        }
        for name, (family, command) in _COMPOSE_CONTRACTS.items()
    }
    manifest = [
        {"image": image, "source_commit": revision, "image_id": f"sha256:{'a' * 64}"}
        for image in images.values()
    ]
    return {"services": services}, manifest


def _run_compose_validator(
    validator: Path,
    compose: dict[str, Any],
    manifest: list[dict[str, str]],
    revision: str,
    tmp_path: Path,
) -> subprocess.CompletedProcess[str]:
    compose_path = tmp_path / "rendered-compose.json"
    manifest_path = tmp_path / "MANIFEST.json"
    compose_path.write_text(json.dumps(compose), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    environment = os.environ.copy()
    environment.update(
        {
            "FE012_21_RENDERED_COMPOSE_CONFIG": str(compose_path),
            "FE012_21_MANIFEST_FILE": str(manifest_path),
            "FE012_21_IMAGE_REVISION": revision,
        }
    )
    return subprocess.run(
        [sys.executable, str(validator)],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def test_compose_render_null_entrypoints_are_defaults_for_all_contract_services(
    tmp_path: Path,
) -> None:
    revision = "0123456789abcdef0123456789abcdef01234567"
    compose, manifest = _compose_fixture(revision)
    validator = tmp_path / "compose-contract.py"
    validator.write_text(_compose_validator_source(), encoding="utf-8")

    result = _run_compose_validator(validator, compose, manifest, revision, tmp_path)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("mismatch", [False, True])
def test_compose_collaboration_enablement_requires_consistent_roles(tmp_path, monkeypatch, mismatch):
    revision = "0123456789abcdef0123456789abcdef01234567"
    compose, manifest = _compose_fixture(revision)
    services = compose["services"]
    for role in ("api", "revoke-worker"):
        services[role]["environment"]["APP_COLLABORATION_ENABLED"] = "true"
    services["gateway"]["environment"]["GATEWAY_COLLABORATION_ENABLED"] = (
        "false" if mismatch else "true"
    )
    services["guacamole"] = {"environment": {"REMOTE_OPS_COLLABORATION_ENABLED": "true"}}
    monkeypatch.setenv("FE010_PACKAGE_ENABLED", "true")
    validator = tmp_path / "compose-contract.py"
    validator.write_text(_compose_validator_source(), encoding="utf-8")
    result = _run_compose_validator(validator, compose, manifest, revision, tmp_path)
    if mismatch:
        assert result.returncode == 1 and "REASON=COLLABORATION_SCHEMA_INVALID" in result.stderr
    else:
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("service", sorted(_COMPOSE_CONTRACTS))
@pytest.mark.parametrize(
    "override", ["/bin/sh", "", []], ids=["non-null", "empty-string", "empty-list"]
)
def test_compose_render_entrypoint_overrides_are_rejected(
    service: str, override: object, tmp_path: Path
) -> None:
    revision = "0123456789abcdef0123456789abcdef01234567"
    compose, manifest = _compose_fixture(revision)
    compose["services"][service]["entrypoint"] = override
    validator = tmp_path / "compose-contract.py"
    validator.write_text(_compose_validator_source(), encoding="utf-8")

    result = _run_compose_validator(validator, compose, manifest, revision, tmp_path)

    assert result.returncode != 0
    assert "COMPOSE_ENTRYPOINT_OVERRIDE" in result.stderr


@pytest.mark.parametrize("service", sorted(_COMPOSE_CONTRACTS))
def test_compose_render_service_commands_are_fixed(
    service: str, tmp_path: Path
) -> None:
    revision = "0123456789abcdef0123456789abcdef01234567"
    compose, manifest = _compose_fixture(revision)
    compose["services"][service]["command"] = ["sh", "-c", "true"]
    validator = tmp_path / "compose-contract.py"
    validator.write_text(_compose_validator_source(), encoding="utf-8")

    result = _run_compose_validator(validator, compose, manifest, revision, tmp_path)

    assert result.returncode != 0
    assert "COMPOSE_COMMAND_OVERRIDE" in result.stderr


@pytest.mark.parametrize("service", sorted(_COMPOSE_CONTRACTS))
@pytest.mark.parametrize(
    "key,value,reason",
    [
        ("EVENT_CONTRACT_VERSION", "v0", "COMPOSE_CAPABILITY_MISSING"),
        ("FE012_21_EVENT_CONTRACT_VERSION", "v0", "COMPOSE_CAPABILITY_MISSING"),
        ("FE012_21_EVENT_CAPABILITIES", "v1,receipt", "COMPOSE_CAPABILITIES_MISSING"),
    ],
)
def test_compose_render_capabilities_are_fixed(
    service: str, key: str, value: str, reason: str, tmp_path: Path
) -> None:
    revision = "0123456789abcdef0123456789abcdef01234567"
    compose, manifest = _compose_fixture(revision)
    compose["services"][service]["environment"][key] = value
    validator = tmp_path / "compose-contract.py"
    validator.write_text(_compose_validator_source(), encoding="utf-8")

    result = _run_compose_validator(validator, compose, manifest, revision, tmp_path)

    assert result.returncode != 0
    assert reason in result.stderr


@pytest.mark.parametrize(
    "mutation",
    ["source_commit", "image_id", "image_reference"],
)
def test_compose_render_images_must_match_revision_manifest(
    mutation: str, tmp_path: Path
) -> None:
    revision = "0123456789abcdef0123456789abcdef01234567"
    compose, manifest = _compose_fixture(revision)
    if mutation == "source_commit":
        manifest[0]["source_commit"] = "f" * 40
    elif mutation == "image_id":
        manifest[0]["image_id"] = "sha256:invalid"
    else:
        manifest[0]["image"] = "local/unbound:test"
    validator = tmp_path / "compose-contract.py"
    validator.write_text(_compose_validator_source(), encoding="utf-8")

    result = _run_compose_validator(validator, compose, manifest, revision, tmp_path)

    assert result.returncode != 0
    assert "IMAGE_MANIFEST_BINDING_INVALID" in result.stderr


def test_compose_render_keeps_services_in_their_image_family(tmp_path: Path) -> None:
    revision = "0123456789abcdef0123456789abcdef01234567"
    compose, manifest = _compose_fixture(revision)
    compose["services"]["gateway-worker"]["image"] = compose["services"]["api"]["image"]
    validator = tmp_path / "compose-contract.py"
    validator.write_text(_compose_validator_source(), encoding="utf-8")

    result = _run_compose_validator(validator, compose, manifest, revision, tmp_path)

    assert result.returncode != 0
    assert "COMPOSE_IMAGE_REFERENCE_MISMATCH" in result.stderr


@pytest.mark.parametrize(
    "entrypoint",
    ["app-entrypoint.sh", "gateway-entrypoint.sh"],
)
def test_entrypoint_fails_closed_when_contract_preflight_is_not_executable(
    entrypoint: str, tmp_path: Path
) -> None:
    bash = os.environ.get("REMOTEOPS_BASH") or shutil.which("bash")
    if not bash:
        pytest.skip("Git Bash is not configured")
    source = (PREFLIGHT.parent / entrypoint).read_text(encoding="utf-8")
    start = source.index("preflight_bin=/usr/local/bin/fe012-21-contract-preflight")
    guard_end = source.index("\n\n", start)
    guard = source[start:guard_end]
    missing_program = tmp_path / "missing-contract-preflight"
    guard = guard.replace(
        "preflight_bin=/usr/local/bin/fe012-21-contract-preflight",
        f"preflight_bin={shlex.quote(str(missing_program).replace(chr(92), '/'))}",
        1,
    )
    result = subprocess.run(
        [bash, "-c", f"{guard}\nprintf 'SERVICE_STARTED\\n'\n"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "PREFLIGHT_EXECUTABLE_MISSING" in result.stderr
    assert "SERVICE_STARTED" not in result.stdout


def _gateway_schema(database: Path) -> None:
    sys.path.insert(0, str(REPOSITORY_ROOT / "gateway"))
    from app.models import Base

    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.execute(
                text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            )
            connection.execute(
                text(
                    "INSERT INTO alembic_version (version_num) VALUES ('0003_fe01221_event_contract')"
                )
            )
    finally:
        engine.dispose()


@pytest.mark.skipif(
    shutil.which("bash") is None
    or shutil.which("python3") is None
    or shutil.which("docker") is None
    or not (REPOSITORY_ROOT / "deploy" / "p2-003" / ".env").is_file()
    or not (
        REPOSITORY_ROOT / "deploy" / "p2-003" / "offline-images" / "MANIFEST.json"
    ).is_file(),
    reason="host preflight contract requires the Ubuntu Docker/package toolchain",
)
def test_host_preflight_reads_primary_schema_and_blocks_legacy_identity(
    tmp_path: Path,
) -> None:
    database = tmp_path / "gateway.db"
    _gateway_schema(database)
    revision = "0123456789abcdef0123456789abcdef01234567"
    provenance = tmp_path / "provenance.txt"
    provenance.write_text(f"source_commit={revision}\n", encoding="utf-8")
    environment = os.environ.copy()
    environment.update(
        {
            "EVENT_CONTRACT_VERSION": "v1",
            "FE012_21_EVENT_CONTRACT_VERSION": "v1",
            "FE012_21_EVENT_CAPABILITIES": "v1,receipt,manual_hold",
            "FE012_21_HOST_ROLE": "gateway",
            "FE012_21_HOST_DATABASE_URL": f"sqlite:///{database.as_posix()}",
            "FE012_21_IMAGE_REVISION": revision,
            "FE012_21_PACKAGE_PROVENANCE_FILE": str(provenance),
        }
    )

    passed = subprocess.run(
        ["bash", str(PREFLIGHT), "SERVICE", "--host-preflight"],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert passed.returncode == 0, passed.stderr
    assert "SCOPE=HOST_SCHEMA" in passed.stdout

    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO gateway_event_outbox "
                    "(event_id, event_key, event_type, lease_id, launch_reference, "
                    "guacamole_session_id, body, body_sha256, status, attempts, "
                    "next_attempt_at, created_at) VALUES "
                    "(:event_id, :event_key, 'connect', :lease_id, :launch_reference, "
                    ":session_id, '{}', :body_sha256, 'READY', 0, :next_attempt_at, :created_at)"
                ),
                {
                    "event_id": b"legacy-event-id-01",
                    "event_key": "connect|legacy-preflight",
                    "lease_id": b"legacy-lease-id-01",
                    "launch_reference": "remote-launch:legacy",
                    "session_id": "legacy-session",
                    "body_sha256": "a" * 64,
                    "next_attempt_at": "2026-09-13 00:00:00",
                    "created_at": "2026-09-13 00:00:00",
                },
            )
    finally:
        engine.dispose()

    blocked = subprocess.run(
        ["bash", str(PREFLIGHT), "SERVICE", "--host-preflight"],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert blocked.returncode != 0
    assert "LEGACY_EVENT_IDENTITY_BLOCKER" in blocked.stderr


def _schema_python_source(scope: str) -> str:
    source = PREFLIGHT.read_text(encoding="utf-8")
    if scope == "host":
        anchor = (
            'FE012_21_HOST_ROLE="$role" FE012_21_HOST_DATABASE_URL="$host_url" '
            "python3 - <<'PY'\n"
        )
        start = source.index(anchor) + len(anchor)
    elif scope == "service":
        anchor = "python - <<'PY'\n"
        start = source.rindex(anchor) + len(anchor)
    else:
        raise AssertionError(f"unknown schema preflight scope: {scope}")
    end = source.index("\nPY\n", start)
    return source[start:end]


_BACKEND_COLUMNS = {
    "proxmox_refresh_control": {
        "id", "enabled", "owner_hash", "claim_until", "heartbeat_at", "circuit_until",
        "consecutive_failures", "time_block", "pending_instance_id", "pending_generation",
        "pending_owner_hash", "pending_binding_revision", "pending_binding_hash", "pending_deadline",
    },
    "audit_logs": {
        "actor_user_id", "action", "object_type", "result", "source_ip", "change_summary",
        "occurred_at",
    },
    "remote_sessions": {
        "connect_event_id",
        "disconnect_event_id",
        "connection_id",
        "launch_reference",
        "ticket_digest",
        "browser_session_digest",
        "release_generation",
        "release_binding_fingerprint",
    },
    "guacamole_event_receipts": {
        "event_id",
        "event_type",
        "lease_id",
        "launch_reference",
        "connection_id",
        "guacamole_session_id",
        "ticket_digest",
        "browser_session_digest",
        "canonicalization_version",
        "payload_sha256",
        "status",
        "result_http_status",
        "result_code",
        "remote_session_id",
        "accepted_release_generation",
        "witness_recorded_at",
        "created_at",
        "committed_at",
    },
}

_GATEWAY_COLUMNS = {
    "gateway_event_outbox": {
        "ticket_digest",
        "browser_session_digest",
        "last_error_code",
        "last_error_http_status",
        "status",
        "last_error_class",
    }
}

_EVENT_INDEXES = [
    {
        "name": "uq_remote_sessions_connect_event_id",
        "column_names": ["connect_event_id"],
        "unique": True,
    },
    {
        "name": "uq_remote_sessions_disconnect_event_id",
        "column_names": ["disconnect_event_id"],
        "unique": True,
    },
    {
        "name": "ix_remote_sessions_remote_event_identity",
        "column_names": ["lease_id", "launch_reference"],
        "unique": False,
    },
]

_RECEIPT_SEMANTIC_COLUMNS = [
    "event_type",
    "lease_id",
    "launch_reference",
    "guacamole_session_id",
]
_RECEIPT_TERMINAL_COLUMNS = ["event_type", "status", "committed_at"]


class _FakeSchemaInspector:
    def __init__(
        self,
        role: str,
        fault: str | None = None,
        semantic_reflection: str = "constraint",
    ) -> None:
        self.role = role
        self.fault = fault
        self.semantic_reflection = semantic_reflection
        self.indexes = [dict(item) for item in _EVENT_INDEXES]
        self.unique_constraints: list[dict[str, Any]] = []
        self.columns = {
            name: [{"name": column} for column in columns]
            for name, columns in (
                _BACKEND_COLUMNS.items()
                if role == "backend"
                else _GATEWAY_COLUMNS.items()
            )
        }
        if role == "backend":
            self.columns["proxmox_refresh_control"].extend([
                {"name": name, "type": type_, "nullable": True, "default": None}
                for name, type_ in {
                    "runtime_reported_at": mysql.DATETIME(fsp=6),
                    "runtime_capability_enabled": mysql.TINYINT(display_width=1),
                    "runtime_report_version": mysql.INTEGER(), "runtime_report": mysql.JSON(),
                }.items()
            ])
            if fault == "receipt_connection_id_missing":
                self.columns["guacamole_event_receipts"] = [
                    item
                    for item in self.columns["guacamole_event_receipts"]
                    if item["name"] != "connection_id"
                ]
            if fault == "connect_event_not_unique":
                self.indexes[0]["unique"] = False
            if fault == "disconnect_event_not_single_column":
                self.indexes[1]["column_names"] = ["disconnect_event_id", "lease_id"]
            if fault == "identity_unique":
                self.indexes[2]["unique"] = True
            if fault == "identity_column_order":
                self.indexes[2]["column_names"] = ["launch_reference", "lease_id"]
            if fault == "terminal_missing":
                terminal = []
            elif fault == "terminal_unique":
                terminal = [
                    {
                        "name": "ix_guacamole_event_receipts_terminal",
                        "column_names": list(_RECEIPT_TERMINAL_COLUMNS),
                        "unique": True,
                    }
                ]
            else:
                terminal = [
                    {
                        "name": "ix_guacamole_event_receipts_terminal",
                        "column_names": list(_RECEIPT_TERMINAL_COLUMNS),
                        "unique": False,
                    }
                ]
            self.indexes.extend(terminal)
            semantic_columns = list(_RECEIPT_SEMANTIC_COLUMNS)
            if fault == "semantic_column_order":
                semantic_columns = [
                    "event_type",
                    "launch_reference",
                    "lease_id",
                    "guacamole_session_id",
                ]
            semantic = {
                "name": "uq_guacamole_event_receipts_semantic",
                "column_names": semantic_columns,
            }
            if fault == "semantic_missing":
                pass
            elif semantic_reflection == "index":
                self.indexes.append({**semantic, "unique": True})
            else:
                self.unique_constraints.append(semantic)
        else:
            if fault and fault.startswith("gateway_column_missing:"):
                missing = fault.partition(":")[2]
                self.columns["gateway_event_outbox"] = [
                    item
                    for item in self.columns["gateway_event_outbox"]
                    if item["name"] != missing
                ]
            status_length = 16 if fault != "status_width" else 15
            if fault == "status_width_unknown":
                status_length = None
            error_class_length = 64 if fault != "last_error_class_width" else 63
            if fault == "last_error_class_width_unknown":
                error_class_length = None
            self.columns["gateway_event_outbox"].extend(
                [
                    {"name": "status", "type": SimpleNamespace(length=status_length)},
                    {
                        "name": "last_error_class",
                        "type": SimpleNamespace(length=error_class_length),
                    },
                ]
            )

    def has_table(self, table: str) -> bool:
        return table in self.columns or table == "alembic_version"

    def get_columns(self, table: str) -> list[dict[str, Any]]:
        return self.columns[table]

    def get_indexes(self, table: str) -> list[dict[str, Any]]:
        if table == "remote_sessions":
            return [
                item
                for item in self.indexes
                if item["name"].startswith(("uq_remote_sessions", "ix_remote_sessions"))
            ]
        if table == "guacamole_event_receipts":
            return [
                item
                for item in self.indexes
                if item["name"].startswith(
                    ("uq_guacamole_event_receipts", "ix_guacamole_event_receipts")
                )
            ]
        return []

    def get_unique_constraints(self, table: str) -> list[dict[str, Any]]:
        if table == "guacamole_event_receipts":
            return self.unique_constraints
        return []


class _FakeSchemaResult:
    def __init__(self, value: Any = 0) -> None:
        self.value = value

    def scalar(self) -> Any:
        return self.value

    def scalar_one(self) -> Any:
        return self.value

    def scalars(self) -> list[Any]:
        return self.value if isinstance(self.value, list) else [self.value]


class _FakeSchemaConnection:
    def __init__(self, revision: str | list[str]) -> None:
        self.revision = revision
        self.statements: list[str] = []

    def execute(self, statement: Any) -> _FakeSchemaResult:
        sql = str(statement)
        self.statements.append(sql)
        assert sql.lstrip().upper().startswith("SELECT")
        value = self.revision if "FROM alembic_version" in sql else (
            1 if "FROM proxmox_refresh_control" in sql else 0
        )
        return _FakeSchemaResult(value)


class _FakeSchemaEngine:
    def __init__(self, connection: _FakeSchemaConnection) -> None:
        self.connection = connection

    def begin(self) -> _FakeSchemaEngine:
        return self

    def __enter__(self) -> _FakeSchemaConnection:
        return self.connection

    def __exit__(self, *_: object) -> bool:
        return False


def _execute_schema_preflight(
    scope: str,
    role: str,
    inspector: _FakeSchemaInspector,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    connect_error: Exception | None = None,
    heads: list[str] | None = None,
) -> tuple[int, str, list[str]]:
    expected_revision = (
        "20261003_0024" if role == "backend" else "0003_fe01221_event_contract"
    )
    connection = _FakeSchemaConnection(expected_revision if heads is None else heads)

    def create_engine(*_: Any, **__: Any) -> _FakeSchemaEngine:
        if connect_error is not None:
            raise connect_error
        return _FakeSchemaEngine(connection)

    sqlalchemy = ModuleType("sqlalchemy")
    sqlalchemy.create_engine = create_engine  # type: ignore[attr-defined]
    sqlalchemy.inspect = lambda _connection: inspector  # type: ignore[attr-defined]
    sqlalchemy.text = lambda sql: sql  # type: ignore[attr-defined]
    sqlalchemy.types = types  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sqlalchemy", sqlalchemy)
    database_url = (
        "mysql+pymysql://synthetic-user:SYNTHETIC_DATABASE_SECRET@db.invalid/schema"
    )
    if scope == "host":
        monkeypatch.setenv("FE012_21_HOST_ROLE", role)
        monkeypatch.setenv("FE012_21_HOST_DATABASE_URL", database_url)
    elif role == "backend":
        monkeypatch.delenv("GATEWAY_DATABASE_URL", raising=False)
        monkeypatch.setenv("APP_DATABASE_URL", database_url)
    else:
        monkeypatch.delenv("APP_DATABASE_URL", raising=False)
        monkeypatch.setenv("GATEWAY_DATABASE_URL", database_url)
    monkeypatch.setenv("FE012_21_PREFLIGHT_MARKER", str(tmp_path / "schema.ready"))

    outcome = 0
    try:
        exec(compile(_schema_python_source(scope), str(PREFLIGHT), "exec"), {})
    except SystemExit as exc:
        outcome = exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:
        outcome = 1
        output = f"{type(exc).__name__}: {exc}"
    else:
        output = ""
    captured = capsys.readouterr()
    output = locals().get("output", "") + captured.out + captured.err
    return outcome, output, connection.statements


@pytest.mark.parametrize("scope", ["host", "service"])
@pytest.mark.parametrize("role", ["backend", "gateway"])
@pytest.mark.parametrize("semantic_reflection", ["constraint", "index"])
def test_schema_preflight_accepts_both_roles_and_reflected_unique_contracts(
    scope: str,
    role: str,
    semantic_reflection: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    outcome, output, statements = _execute_schema_preflight(
        scope,
        role,
        _FakeSchemaInspector(role, semantic_reflection=semantic_reflection),
        monkeypatch,
        capsys,
        tmp_path,
    )

    assert outcome == 0, output
    if scope == "service":
        assert "FE012_21_PREFLIGHT=PASS" in output
    else:
        assert "FE012_21_PREFLIGHT=FAIL" not in output
    assert statements and all(
        sql.lstrip().upper().startswith("SELECT") for sql in statements
    )


@pytest.mark.parametrize("scope", ["host", "service"])
@pytest.mark.parametrize("heads", [[], ["20260913_0023"], ["20261003_0024"],
                                   ["0003_fe01221_event_contract", "0003_fe01221_event_contract"]])
def test_a0_gateway_requires_its_single_unchanged_head(
    scope, heads, monkeypatch, capsys, tmp_path,
):
    outcome, output, _ = _execute_schema_preflight(
        scope, "gateway", _FakeSchemaInspector("gateway"), monkeypatch, capsys, tmp_path,
        heads=heads,
    )
    assert outcome != 0
    assert "ALEMBIC_HEAD_MISMATCH" in output


@pytest.mark.parametrize(
    "fault,host_reason,service_reason",
    [
        (
            "receipt_connection_id_missing",
            "SCHEMA_COLUMNS_MISSING",
            "COLUMNS_GUACAMOLE_EVENT_RECEIPTS_MISSING",
        ),
        ("connect_event_not_unique", "SCHEMA_INDEX_INVALID", "SCHEMA_INDEX_INVALID"),
        (
            "disconnect_event_not_single_column",
            "SCHEMA_INDEX_INVALID",
            "SCHEMA_INDEX_INVALID",
        ),
        ("identity_unique", "SCHEMA_INDEX_INVALID", "SCHEMA_INDEX_INVALID"),
        ("identity_column_order", "SCHEMA_INDEX_INVALID", "SCHEMA_INDEX_INVALID"),
        ("semantic_column_order", "SCHEMA_INDEX_INVALID", "SCHEMA_INDEX_INVALID"),
        ("semantic_missing", "SCHEMA_INDEX_INVALID", "SCHEMA_INDEX_INVALID"),
        ("terminal_missing", "SCHEMA_INDEX_INVALID", "SCHEMA_INDEX_INVALID"),
        ("terminal_unique", "SCHEMA_INDEX_INVALID", "SCHEMA_INDEX_INVALID"),
    ],
)
@pytest.mark.parametrize("scope", ["host", "service"])
def test_backend_schema_preflight_rejects_column_and_index_drift(
    fault: str,
    host_reason: str,
    service_reason: str,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    outcome, output, _ = _execute_schema_preflight(
        scope,
        "backend",
        _FakeSchemaInspector("backend", fault=fault),
        monkeypatch,
        capsys,
        tmp_path,
    )

    assert outcome != 0
    reason = host_reason if scope == "host" else service_reason
    assert f"REASON={reason}" in output


@pytest.mark.parametrize(
    "fault",
    [
        "status_width",
        "status_width_unknown",
        "last_error_class_width",
        "last_error_class_width_unknown",
    ],
)
@pytest.mark.parametrize("scope", ["host", "service"])
def test_gateway_schema_preflight_rejects_short_status_columns(
    fault: str,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    outcome, output, _ = _execute_schema_preflight(
        scope,
        "gateway",
        _FakeSchemaInspector("gateway", fault=fault),
        monkeypatch,
        capsys,
        tmp_path,
    )

    assert outcome != 0
    assert "REASON=SCHEMA_COLUMN_WIDTH_INVALID" in output


@pytest.mark.parametrize("scope", ["host", "service"])
@pytest.mark.parametrize(
    "column",
    [
        "ticket_digest",
        "browser_session_digest",
        "last_error_code",
        "last_error_http_status",
    ],
)
def test_gateway_schema_preflight_keeps_all_new_columns_required(
    scope: str,
    column: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    outcome, output, _ = _execute_schema_preflight(
        scope,
        "gateway",
        _FakeSchemaInspector("gateway", fault=f"gateway_column_missing:{column}"),
        monkeypatch,
        capsys,
        tmp_path,
    )

    assert outcome != 0
    reason = (
        "SCHEMA_COLUMNS_MISSING"
        if scope == "host"
        else "COLUMNS_GATEWAY_EVENT_OUTBOX_MISSING"
    )
    assert f"REASON={reason}" in output


@pytest.mark.parametrize("scope", ["host", "service"])
@pytest.mark.parametrize("role", ["backend", "gateway"])
def test_database_errors_are_redacted_in_host_and_service_preflight(
    scope: str,
    role: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    outcome, output, _ = _execute_schema_preflight(
        scope,
        role,
        _FakeSchemaInspector(role),
        monkeypatch,
        capsys,
        tmp_path,
        connect_error=RuntimeError("driver exposed SYNTHETIC_DATABASE_SECRET"),
    )

    assert outcome != 0
    assert "REASON=SCHEMA_PREFLIGHT_UNAVAILABLE" in output
    assert "SYNTHETIC_DATABASE_SECRET" not in output
