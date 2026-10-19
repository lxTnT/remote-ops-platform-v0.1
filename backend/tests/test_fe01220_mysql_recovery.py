"""FE-012-20 R1 disposable-MySQL recovery assets.

M1 remains the existing
test_fe01220_control.py::test_mysql84_versioned_control_concurrency_asset.
This module adds M2 and M3a-e only. Every live case requires a separate
pre-created schema and credential supplied by the isolated execution window.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fixtures.fe01220_isolated.guard import (
    FROZEN_SOURCE_SHA,
    PROFILE_B_MYSQL_ALIAS,
    PROFILE_B_MYSQL_PORT,
    PROFILE_B_PEER_URLS,
    IsolationContext,
    IsolationGuardError,
    load_authorized_profile,
    validate_profile_b_database_url,
    validate_profile_b_database_urls,
    verify_proof_hashes,
)
from fixtures.fe01220_isolated.profile_b_gate import _run_profile_b_target_gate
from sqlalchemy import (
    Boolean,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    event,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import AuditLog, ProxmoxRefreshControl, utcnow
from app.proxmox import control as control_module
from app.proxmox.control import (
    ControlRequest,
    _attestation_hash,
    _attestation_payload,
    canonical_request_hash,
)
from app.tasks.proxmox_refresh_scheduler import settle_pending

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = ROOT / "backend" / "tests" / "fixtures" / "fe01220_isolated"
HEAD = "20260913_0023"
PREFLIGHT_URL_VARS = PROFILE_B_PEER_URLS[-2:]
CASE_URL_VARS = {
    "M2": "FE01220_R1_MYSQL_URL_M2",
    "M3A": "FE01220_R1_MYSQL_URL_M3A",
    "M3B": "FE01220_R1_MYSQL_URL_M3B",
    "M3C": "FE01220_R1_MYSQL_URL_M3C",
    "M3D": "FE01220_R1_MYSQL_URL_M3D",
    "M3E": "FE01220_R1_MYSQL_URL_M3E",
}
PEER_URL_VARS = PROFILE_B_PEER_URLS
LOCK_TIMEOUT_CODE = 1205
MYSQL_ALIAS = PROFILE_B_MYSQL_ALIAS
MYSQL_PORT = PROFILE_B_MYSQL_PORT


@dataclass
class MysqlCase:
    name: str
    url: str
    engine: Engine
    sessions: sessionmaker[Session]
    owner_hash: str
    mysql_target: dict[str, object]
    lifecycle: CaseLifecycle


@dataclass(frozen=True)
class PeerDatabaseIdentity:
    schema: str
    username: str
    host: str
    port: int


@dataclass
class CaseLifecycle:
    active_connection_ids: set[int] = field(default_factory=set)
    connection_lock: threading.Lock = field(default_factory=threading.Lock)
    worker_threads: list[threading.Thread] = field(default_factory=list)
    cleanup_allowed: bool = True
    pending_reason: str | None = None


@dataclass
class CliObservation:
    factory_calls: int
    events: list[str]
    connections: list[object]
    writer_select_started: threading.Event
    verify_select_started: threading.Event
    mysql_error_codes: list[int | str]
    driver_failures: list[dict[str, object]]
    engines: list[Engine]


class CaseDatabaseTargetError(RuntimeError):
    """A fixed, sanitized reason code for a rejected disposable DB target."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _profile_b_context() -> IsolationContext:
    if os.name == "nt":
        pytest.skip("MySQL recovery assets require the isolated Linux container")
    if (
        os.getenv("FE01220_R1_OPT_IN") != "1"
        or os.getenv("FE01220_R1_PROFILE") != "B"
        or os.getenv("RUN_FE01220_MYSQL") != "1"
        or os.getenv("FE01220_MYSQL_DISPOSABLE") != "1"
    ):
        pytest.skip("Profile B and all explicit MySQL disposable opt-ins are required")
    try:
        context = load_authorized_profile("B")
        verify_proof_hashes(context, fixture_manifest=FIXTURE_ROOT / "source_sha256.json")
    except IsolationGuardError as error:
        pytest.fail(f"isolated execution guard: {error.code}")
    if os.getenv("PYTEST_XDIST_WORKER"):
        pytest.fail("M1 and M2/M3 disposable schemas must run serially")
    return context


def _mysql_target(context: IsolationContext) -> dict[str, object]:
    target = context.proof.get("mysql_target")
    if not isinstance(target, dict):
        raise CaseDatabaseTargetError("MYSQL_TARGET_MISSING")
    return target


def _parse_peer_url(
    variable: str,
    raw_url: str | None,
    target: dict[str, object],
) -> PeerDatabaseIdentity:
    try:
        schema, username = validate_profile_b_database_url(
            {variable: raw_url} if raw_url else {}, variable, target
        )
        url: URL = make_url(raw_url)
    except IsolationGuardError as error:
        raise CaseDatabaseTargetError(error.code) from None
    except Exception:
        raise CaseDatabaseTargetError("DATABASE_URL_INVALID") from None
    return PeerDatabaseIdentity(
        schema=schema,
        username=username,
        host=str(url.host),
        port=int(url.port),
    )


def _validate_peer_urls(
    environ: Mapping[str, str],
    target: dict[str, object],
) -> dict[str, PeerDatabaseIdentity]:
    try:
        validated = validate_profile_b_database_urls(environ, target)
    except IsolationGuardError as error:
        raise CaseDatabaseTargetError(error.code) from None
    return {
        variable: PeerDatabaseIdentity(
            schema=schema,
            username=username,
            host=MYSQL_ALIAS,
            port=MYSQL_PORT,
        )
        for variable, (schema, username) in validated.items()
    }


def _schema_identities(context: IsolationContext) -> dict[str, PeerDatabaseIdentity]:
    missing = [name for name in PEER_URL_VARS if not os.getenv(name)]
    if missing:
        pytest.skip("isolated runner did not assign every exclusive schema credential")
    try:
        return _validate_peer_urls(os.environ, _mysql_target(context))
    except CaseDatabaseTargetError as error:
        pytest.fail(f"isolated database target guard: {error.code}")


@contextlib.contextmanager
def _case_database_settings(raw_url: str | None) -> Iterator[None]:
    previous_url = os.environ.get("APP_DATABASE_URL")
    had_previous_url = "APP_DATABASE_URL" in os.environ
    try:
        if not raw_url:
            raise CaseDatabaseTargetError("APP_DATABASE_URL_MISSING")
        try:
            expected = make_url(raw_url)
        except Exception:
            raise CaseDatabaseTargetError("DATABASE_URL_INVALID") from None
        os.environ["APP_DATABASE_URL"] = raw_url
        get_settings.cache_clear()
        try:
            settings = get_settings()
            effective_value = settings.database_url.get_secret_value()
            effective = make_url(effective_value) if effective_value else None
        except Exception:
            raise CaseDatabaseTargetError("APP_DATABASE_SETTINGS_UNAVAILABLE") from None
        if effective is None:
            raise CaseDatabaseTargetError("APP_DATABASE_URL_MISSING")
        if effective != expected:
            raise CaseDatabaseTargetError("APP_DATABASE_URL_TARGET_MISMATCH")
        yield
    finally:
        if had_previous_url:
            assert previous_url is not None
            os.environ["APP_DATABASE_URL"] = previous_url
        else:
            os.environ.pop("APP_DATABASE_URL", None)
        get_settings.cache_clear()


def _assert_mysql_identity_values(
    row: tuple[object, ...] | None,
    target: dict[str, object],
    expected_schema: str,
) -> None:
    if row is None or len(row) != 3:
        raise CaseDatabaseTargetError("MYSQL_IDENTITY_UNAVAILABLE")
    server_uuid, database_name, server_port = row
    if server_uuid != target.get("server_uuid"):
        raise CaseDatabaseTargetError("MYSQL_SERVER_UUID_MISMATCH")
    if database_name != expected_schema:
        raise CaseDatabaseTargetError("MYSQL_DATABASE_MISMATCH")
    if server_port != target.get("port"):
        raise CaseDatabaseTargetError("MYSQL_SERVER_PORT_MISMATCH")


def _mysql_connect_guard(
    target: dict[str, object], expected_schema: str
) -> Callable[[Any, Any], None]:
    def verify_connection(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = None
        try:
            cursor = dbapi_connection.cursor()
            cursor.execute("SELECT @@server_uuid, DATABASE(), @@port")
            row = cursor.fetchone()
        except Exception:
            raise CaseDatabaseTargetError("MYSQL_IDENTITY_QUERY_FAILED") from None
        finally:
            if cursor is not None:
                with contextlib.suppress(Exception):
                    cursor.close()
        _assert_mysql_identity_values(row, target, expected_schema)

    return verify_connection


def _upgrade_case_schema(
    config: Config,
    revision: str,
    *,
    case: str,
    raw_url: str | None,
    target: dict[str, object],
    expected_schema: str,
    upgrade: Callable[[Config, str], object] | None = None,
) -> None:
    variable = CASE_URL_VARS[case]
    peer = _parse_peer_url(variable, raw_url, target)
    if peer.schema != expected_schema:
        raise CaseDatabaseTargetError("DATABASE_URL_TARGET_MISMATCH")
    try:
        configured_url = make_url(config.get_main_option("sqlalchemy.url"))
    except Exception:
        raise CaseDatabaseTargetError("ALEMBIC_URL_INVALID") from None
    if configured_url != make_url(raw_url):
        raise CaseDatabaseTargetError("ALEMBIC_URL_TARGET_MISMATCH")

    with _case_database_settings(raw_url):
        listener = _mysql_connect_guard(target, expected_schema)
        event.listen(Engine, "connect", listener)
        try:
            (upgrade or command.upgrade)(config, revision)
        finally:
            event.remove(Engine, "connect", listener)


def _track_engine_connections(engine: Engine, lifecycle: CaseLifecycle) -> None:
    def checkout(
        _dbapi_connection: Any,
        connection_record: Any,
        _connection_proxy: Any,
    ) -> None:
        with lifecycle.connection_lock:
            lifecycle.active_connection_ids.add(id(connection_record))

    def checkin(_dbapi_connection: Any, connection_record: Any) -> None:
        with lifecycle.connection_lock:
            lifecycle.active_connection_ids.discard(id(connection_record))

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)


def _exception_code(error: BaseException) -> int | None:
    value = getattr(error, "errno", None)
    if type(value) is int:
        return value
    args = getattr(error, "args", ())
    if args and type(args[0]) is int:
        return args[0]
    return None


def _driver_failure_metadata(factory_index: int, error: BaseException) -> dict[str, object]:
    chain: list[BaseException] = []
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen and len(chain) < 8:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    root = chain[-1]
    return {
        "factory": factory_index,
        "driver_error_type": f"{type(error).__module__}.{type(error).__name__}",
        "driver_errno": _exception_code(error),
        "root_cause_type": f"{type(root).__module__}.{type(root).__name__}",
        "root_cause_errno": _exception_code(root),
    }


def _is_expected_connection_refusal(
    observation: CliObservation,
    *,
    factory_index: int,
) -> bool:
    matches = [
        failure
        for failure in observation.driver_failures
        if failure.get("factory") == factory_index
    ]
    return (
        len(matches) == 1
        and matches[0].get("driver_error_type") == "pymysql.err.OperationalError"
        and matches[0].get("driver_errno") == 2003
        and matches[0].get("root_cause_type") == "builtins.ConnectionRefusedError"
        and matches[0].get("root_cause_errno") == errno.ECONNREFUSED
    )


def _cleanup_blockers(
    *,
    worker_threads: list[Any],
    active_connection_count: int,
    cleanup_allowed: bool,
    pending_reason: str | None,
) -> list[str]:
    blockers: list[str] = []
    if not cleanup_allowed:
        blockers.append(pending_reason or "CLEANUP_NOT_ALLOWED")
    if any(thread.is_alive() for thread in worker_threads):
        blockers.append("BACKGROUND_THREAD_ACTIVE")
    if active_connection_count:
        blockers.append("DATABASE_CONNECTION_ACTIVE")
    return blockers


def _case_lifecycle_blockers(lifecycle: CaseLifecycle) -> list[str]:
    with lifecycle.connection_lock:
        active_connection_count = len(lifecycle.active_connection_ids)
    return _cleanup_blockers(
        worker_threads=lifecycle.worker_threads,
        active_connection_count=active_connection_count,
        cleanup_allowed=lifecycle.cleanup_allowed,
        pending_reason=lifecycle.pending_reason,
    )


def _run_if_case_quiescent(
    lifecycle: CaseLifecycle,
    cleanup_action: Callable[[], None],
) -> list[str]:
    blockers = _case_lifecycle_blockers(lifecycle)
    if blockers:
        return blockers
    cleanup_action()
    return []


def _assert_mysql_connection_target(
    connection: Any,
    target: dict[str, object],
    expected_schema: str,
) -> None:
    try:
        row = tuple(connection.exec_driver_sql("SELECT @@server_uuid, DATABASE(), @@port").one())
    except Exception:
        raise CaseDatabaseTargetError("MYSQL_IDENTITY_QUERY_FAILED") from None
    _assert_mysql_identity_values(row, target, expected_schema)


def _record_pending_external_cleanup(
    context: IsolationContext,
    case: str,
    lifecycle: CaseLifecycle,
    blockers: list[str],
) -> None:
    path = context.evidence_dir / f"fe01220-r1-{case.lower()}-pending-cleanup.json"
    try:
        path.write_text(
            json.dumps(
                {
                    "schema": "fe01220-r1-pending-cleanup-v1",
                    "run_id": context.run_id,
                    "case": case,
                    "cleanup_allowed": lifecycle.cleanup_allowed,
                    "blockers": blockers,
                    "background_threads": [
                        {"name": thread.name, "alive": thread.is_alive()}
                        for thread in lifecycle.worker_threads
                    ],
                    "active_database_connection_count": len(lifecycle.active_connection_ids),
                    "database_urls_recorded": False,
                },
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        path.chmod(0o600)
    except OSError:
        pytest.fail("HARNESS_FAILURE: pending external cleanup evidence could not be written")


def _teardown_case_schema(
    context: IsolationContext,
    case: str,
    lifecycle: CaseLifecycle,
    cleanup_action: Callable[[], None],
) -> None:
    try:
        blockers = _run_if_case_quiescent(lifecycle, cleanup_action)
    except CaseDatabaseTargetError as error:
        lifecycle.cleanup_allowed = False
        lifecycle.pending_reason = error.code
        _record_pending_external_cleanup(context, case, lifecycle, [error.code])
        pytest.exit(
            "HARNESS_FAILURE: cleanup target was not proof-bound; schema teardown stopped",
            returncode=2,
        )
    except Exception:
        lifecycle.cleanup_allowed = False
        lifecycle.pending_reason = "SCHEMA_TEARDOWN_FAILED"
        _record_pending_external_cleanup(context, case, lifecycle, ["SCHEMA_TEARDOWN_FAILED"])
        pytest.exit(
            "HARNESS_FAILURE: schema teardown failed; external cleanup is pending",
            returncode=2,
        )
    if blockers:
        _record_pending_external_cleanup(context, case, lifecycle, blockers)
        pytest.exit(
            "HARNESS_FAILURE: case is not quiescent; schema teardown is prohibited",
            returncode=2,
        )


def _initialize_case_seed(sessions: sessionmaker[Session], owner_hash: str) -> None:
    audit_count = (
        select(func.count())
        .select_from(AuditLog)
        .where(
            AuditLog.action == control_module.CONTROL_AUDIT_ACTION,
            AuditLog.object_type == control_module.CONTROL_OBJECT_TYPE,
        )
    )
    with sessions() as setup:
        # This recovery fixture intentionally runs against the historical
        # 0022 schema; the current ORM has additive 0024/0026 columns.
        control_table = Table(
            "proxmox_refresh_control",
            MetaData(),
            Column("id", Integer),
            Column("enabled", Boolean),
            Column("owner_hash", String(64)),
        )
        controls = setup.execute(select(control_table)).mappings().all()
        assert len(controls) == 1 and controls[0]["id"] == 1
        control = controls[0]
        assert control["enabled"] is False and control["owner_hash"] is None
        assert setup.scalar(audit_count) == 0
        setup.execute(
            control_table.update()
            .where(control_table.c.id == 1)
            .values(enabled=True, owner_hash=owner_hash)
        )
        setup.commit()
    with sessions() as readback:
        control_table = Table("proxmox_refresh_control", MetaData(), autoload_with=readback.bind)
        controls = readback.execute(select(control_table)).mappings().all()
        assert len(controls) == 1 and controls[0]["id"] == 1
        assert controls[0]["enabled"] is True and controls[0]["owner_hash"] == owner_hash
        assert readback.scalar(audit_count) == 0


@contextlib.contextmanager
def _disposable_case(case: str) -> Iterator[MysqlCase]:
    context = _profile_b_context()
    identities = _schema_identities(context)
    variable = CASE_URL_VARS[case]
    peer = identities[variable]
    raw_url = os.getenv(variable)
    target = _mysql_target(context)
    if not raw_url:
        pytest.skip(f"{variable} is required for this case")
    try:
        case_peer = _parse_peer_url(variable, raw_url, target)
    except CaseDatabaseTargetError as error:
        pytest.fail(f"isolated database target guard: {error.code}")
    if case_peer != peer:
        pytest.fail("isolated database target changed after peer-schema checks")

    engine = create_engine(
        raw_url,
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
        pool_timeout=2,
    )
    lifecycle = CaseLifecycle()
    _track_engine_connections(engine, lifecycle)
    owned = False
    owner_hash = hashlib.sha256(f"{context.run_id}:{case}:{uuid.uuid4()}".encode()).hexdigest()
    try:
        with engine.connect() as connection:
            _assert_mysql_connection_target(connection, target, peer.schema)
            version = str(connection.exec_driver_sql("SELECT VERSION()").scalar_one())
            if not version.startswith("8.4."):
                pytest.fail("case database is not MySQL 8.4")
            if inspect(connection).get_table_names():
                pytest.fail("case schema is not initially empty")
        config = Config(str(ROOT / "backend" / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", raw_url.replace("%", "%%"))
        config.set_main_option("script_location", str(ROOT / "backend" / "alembic"))
        if ScriptDirectory.from_config(config).get_heads() != [HEAD]:
            pytest.fail("backend migration head differs from the frozen contract")
        owned = True
        try:
            _upgrade_case_schema(
                config,
                HEAD,
                case=case,
                raw_url=raw_url,
                target=target,
                expected_schema=peer.schema,
            )
        except CaseDatabaseTargetError as error:
            pytest.fail(f"isolated migration target guard: {error.code}")
        sessions = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
        _initialize_case_seed(sessions, owner_hash)
        case_context = MysqlCase(case, raw_url, engine, sessions, owner_hash, target, lifecycle)
        yield case_context
    finally:

        def drop_owned_schema() -> None:
            with engine.begin() as cleanup_connection:
                _assert_mysql_connection_target(cleanup_connection, target, peer.schema)
                Base.metadata.drop_all(cleanup_connection)
                cleanup_connection.execute(text("DROP TABLE IF EXISTS alembic_version"))

        _teardown_case_schema(
            context,
            case,
            lifecycle,
            drop_owned_schema if owned else lambda: None,
        )
        engine.dispose()


def _initial_state(case: MysqlCase) -> tuple[bool, str | None, int]:
    with case.sessions() as session:
        control = session.get(ProxmoxRefreshControl, 1)
        audits = session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == control_module.CONTROL_AUDIT_ACTION,
                AuditLog.object_type == control_module.CONTROL_OBJECT_TYPE,
            )
        )
        if control is None:
            pytest.fail("control row is missing from the owned schema")
        return bool(control.enabled), control.owner_hash, int(audits or 0)


def _disable_request() -> ControlRequest:
    operation_id = str(uuid.uuid4())
    request = ControlRequest(
        action="disable",
        reason="WINDOW_END",
        operation_id=operation_id,
        request_hash="",
        source_commit=FROZEN_SOURCE_SHA,
        api_image_digest="sha256:" + "c" * 64,
        worker_container_id="NONE",
        worker_env_state="STOPPED",
        requested_enabled=False,
        phase="APPLY",
        invocation_id=operation_id,
        input_fingerprint="d" * 64,
        preflight_ok=False,
        preflight_worker_id="NONE",
    )
    return ControlRequest(
        **{
            **request.__dict__,
            "request_hash": canonical_request_hash(request.canonical_fields()),
        }
    )


def _install_attestation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ControlRequest:
    request = _disable_request()
    lock_path = tmp_path / "control.lock"
    lock_path.write_bytes(b"")
    lock_path.chmod(0o600)
    attestation_path = tmp_path / "control.attestation"
    monkeypatch.setattr(control_module, "CONTROL_LOCK_PATH", str(lock_path))
    monkeypatch.setattr(control_module, "CONTROL_ATTESTATION_PATH", str(attestation_path))

    fields = {
        "REMOTE_OPS_CONTROL_OPERATION_ID": request.operation_id,
        "REMOTE_OPS_CONTROL_REQUEST_HASH": request.request_hash,
        "REMOTE_OPS_CONTROL_SOURCE_COMMIT": request.source_commit,
        "REMOTE_OPS_CONTROL_API_IMAGE_DIGEST": request.api_image_digest,
        "REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID": request.worker_container_id,
        "REMOTE_OPS_CONTROL_WORKER_ENV_STATE": request.worker_env_state,
        "REMOTE_OPS_CONTROL_PHASE": request.phase or "",
        "REMOTE_OPS_CONTROL_INVOCATION_ID": request.invocation_id or "",
        "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT": request.input_fingerprint or "",
        "REMOTE_OPS_CONTROL_PREFLIGHT_OK": str(request.preflight_ok).lower(),
        "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID": request.preflight_worker_id or "",
        "REMOTE_OPS_CONTROL_ATTESTATION_PATH": str(attestation_path),
        "REMOTE_OPS_CONTROL_ACTION": request.action,
        "REMOTE_OPS_CONTROL_REASON": request.reason,
    }
    for key, value in fields.items():
        monkeypatch.setenv(key, value)
    lock_stat = lock_path.stat()
    payload = _attestation_payload(
        request,
        lock_inode=f"{lock_stat.st_dev}:{lock_stat.st_ino}",
    )
    payload["attestation_hash"] = _attestation_hash(payload)
    attestation_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    attestation_path.chmod(0o600)
    return request


def _observe_factory(
    monkeypatch: pytest.MonkeyPatch,
    *,
    case: MysqlCase | None = None,
    before_factory: Callable[[int], None] | None = None,
    url_by_factory: dict[int, str] | None = None,
) -> CliObservation:
    import app.cli as cli

    original_factory = cli._control_session_factory
    observation = CliObservation(
        factory_calls=0,
        events=[],
        connections=[],
        writer_select_started=threading.Event(),
        verify_select_started=threading.Event(),
        mysql_error_codes=[],
        driver_failures=[],
        engines=[],
    )

    def factory() -> tuple[Engine, sessionmaker[Session]]:
        observation.factory_calls += 1
        index = observation.factory_calls
        observation.events.append(f"factory-{index}")
        if before_factory is not None:
            before_factory(index)
        old_url = os.environ.get("APP_DATABASE_URL")
        replacement = (url_by_factory or {}).get(index)
        if replacement is not None:
            os.environ["APP_DATABASE_URL"] = replacement
        try:
            engine, sessions = original_factory()
        finally:
            if replacement is not None:
                if old_url is None:
                    os.environ.pop("APP_DATABASE_URL", None)
                else:
                    os.environ["APP_DATABASE_URL"] = old_url
        observation.engines.append(engine)
        if case is not None:
            _track_engine_connections(engine, case.lifecycle)

        def connected(connection: object, _record: Any, current: int = index) -> None:
            observation.connections.append(connection)
            observation.events.append(f"connect-{current}")

        event.listen(engine, "connect", connected)

        def before_cursor(
            _connection: Any,
            _cursor: Any,
            statement: str,
            _parameters: Any,
            _context: Any,
            _executemany: bool,
            current: int = index,
        ) -> None:
            normalized = re.sub(r"\s+", " ", statement).lower()
            if "proxmox_refresh_control" in normalized and "for update" in normalized:
                observation.events.append(f"control-for-update-{current}")
                if current == 1:
                    observation.writer_select_started.set()
                else:
                    observation.verify_select_started.set()

        def handle_error(error_context: Any) -> None:
            original_error = error_context.original_exception
            if isinstance(original_error, BaseException):
                observation.driver_failures.append(_driver_failure_metadata(index, original_error))
                observation.events.append(f"driver-error-{index}")
            args = getattr(original_error, "args", ())
            if args:
                code = args[0]
                observation.mysql_error_codes.append(code if type(code) is int else "NON_NUMERIC")

        event.listen(engine, "before_cursor_execute", before_cursor)
        event.listen(engine, "handle_error", handle_error)
        original_dispose = engine.dispose

        def dispose(*args: Any, **kwargs: Any) -> None:
            observation.events.append(f"dispose-{index}")
            original_dispose(*args, **kwargs)

        engine.dispose = dispose  # type: ignore[method-assign]
        return engine, sessions

    monkeypatch.setattr(cli, "_control_session_factory", factory)
    return observation


def _run_cli(monkeypatch: pytest.MonkeyPatch, request: ControlRequest) -> int:
    import app.cli as cli

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "remote-ops",
            "proxmox-refresh-control",
            "disable",
            "--reason",
            request.reason,
        ],
    )
    return cli.main()


def _assert_cli_failure(output: str, *, code: str, fence: str, owner: str | None = None) -> None:
    lines = set(output.splitlines())
    assert "RESULT: FAIL" in lines
    assert f"CODE: {code}" in lines
    assert f"FENCE_STATE: {fence}" in lines
    assert "DRAIN_STATE: NOT_ATTEMPTED" in lines
    owner_lines = {line for line in lines if line.startswith("DRAIN_OWNER_ATTESTATION:")}
    if owner is None:
        assert not owner_lines
    else:
        assert owner_lines == {f"DRAIN_OWNER_ATTESTATION: {owner}"}


def _record_case(
    path: Path,
    context: IsolationContext,
    *,
    case: str,
    injection: str,
    reached: list[str],
    observation: CliObservation,
    exit_code: int,
    elapsed_seconds: float,
    result: str,
) -> None:
    path.write_text(
        json.dumps(
            {
                "schema": "fe01220-r1-mysql-case-evidence-v1",
                "run_id": context.run_id,
                "profile": context.profile,
                "source_commit": FROZEN_SOURCE_SHA,
                "case": case,
                "entrypoint": "app.cli.main",
                "injection_boundary": injection,
                "reached": reached,
                "factory_calls": observation.factory_calls,
                "events": observation.events,
                "mysql_error_codes": observation.mysql_error_codes,
                "driver_failures": observation.driver_failures,
                "exit_code": exit_code,
                "elapsed_seconds": round(elapsed_seconds, 3),
                "result": result,
                "database_urls_recorded": False,
            },
            sort_keys=True,
            indent=2,
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)


def _refused_url(case: MysqlCase, context: IsolationContext) -> str:
    endpoint = context.proof.get("mysql_refused_endpoint")
    if not isinstance(endpoint, dict):
        pytest.fail("Profile B refused-endpoint evidence is missing")
    try:
        host = str(endpoint["host"])
        port = int(endpoint["port"])
        url = make_url(case.url).set(
            host=host,
            port=port,
            username="r1_refused",
            password="synthetic-refused-endpoint",
        )
    except Exception:
        pytest.fail("Profile B refused-endpoint evidence is invalid")
    return url.render_as_string(hide_password=False)


@contextlib.contextmanager
def _commit_boundary(
    monkeypatch: pytest.MonkeyPatch,
    *,
    after_server_commit: bool,
) -> Iterator[list[bool]]:
    from pymysql.connections import Connection

    original_commit = Connection.commit
    calls: list[bool] = []

    def client_boundary(self: Any) -> None:
        if after_server_commit:
            original_commit(self)
            calls.append(True)
            raise RuntimeError("synthetic client return-boundary interruption")
        calls.append(False)
        raise RuntimeError("synthetic pre-send commit-boundary interruption")

    with monkeypatch.context() as commit_patch:
        commit_patch.setattr(Connection, "commit", client_boundary)
        yield calls


def _final_state(case: MysqlCase) -> tuple[bool, str | None, int]:
    return _initial_state(case)


def _synthetic_mysql_target() -> dict[str, object]:
    schemas = sorted(
        (
            "fe01220_test_r1_m1_case",
            "fe01220_test_r1_m2_case",
            "fe01220_test_r1_m3a_case",
            "fe01220_test_r1_m3b_case",
            "fe01220_test_r1_m3c_case",
            "fe01220_test_r1_m3d_case",
            "fe01220_test_r1_m3e_case",
            "fe01220_test_r1_backend_preflight_case",
            "fe01220_test_r1_gateway_preflight_case",
        )
    )
    return {
        "container_id": "1" * 64,
        "image_id": "sha256:" + "2" * 64,
        "image_digest": "sha256:" + "3" * 64,
        "server_uuid": "11111111-2222-4333-8444-555555555556",
        "network_id": "f" * 64,
        "alias": MYSQL_ALIAS,
        "port": MYSQL_PORT,
        "run_id": "11111111-2222-4333-8444-555555555555",
        "schemas": schemas,
    }


def _synthetic_peer_urls() -> dict[str, str]:
    schemas = {
        "FE01220_MYSQL_URL": "fe01220_test_r1_m1_case",
        "FE01220_R1_MYSQL_URL_M2": "fe01220_test_r1_m2_case",
        "FE01220_R1_MYSQL_URL_M3A": "fe01220_test_r1_m3a_case",
        "FE01220_R1_MYSQL_URL_M3B": "fe01220_test_r1_m3b_case",
        "FE01220_R1_MYSQL_URL_M3C": "fe01220_test_r1_m3c_case",
        "FE01220_R1_MYSQL_URL_M3D": "fe01220_test_r1_m3d_case",
        "FE01220_R1_MYSQL_URL_M3E": "fe01220_test_r1_m3e_case",
        "FE01220_R1_BACKEND_PREFLIGHT_URL": "fe01220_test_r1_backend_preflight_case",
        "FE01220_R1_GATEWAY_PREFLIGHT_URL": "fe01220_test_r1_gateway_preflight_case",
    }
    return {
        variable: (
            f"mysql+pymysql://user{index}:password{index}@{MYSQL_ALIAS}:{MYSQL_PORT}/"
            f"{schemas[variable]}?charset=utf8mb4"
        )
        for index, variable in enumerate(PEER_URL_VARS)
    }


def _case_migration_seed_engine() -> Engine:
    engine = create_engine("sqlite://")
    config = Config(str(ROOT / "backend" / "alembic.ini"))
    revision = ScriptDirectory.from_config(config).get_revision("20260912_0022")
    assert revision is not None
    migration = revision.module
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        migration._create_control_table(guard=migration._DDLGuard(connection))
        AuditLog.__table__.create(connection)
    return engine


@pytest.mark.parametrize("owner_label", ["case-a", "case-b"])
def test_case_migration_seed_updates_once_and_reads_fresh(owner_label: str) -> None:
    engine = _case_migration_seed_engine()
    owner = hashlib.sha256(owner_label.encode()).hexdigest()
    statements: list[str] = []
    created: list[Session] = []
    committed: list[Session] = []

    class TrackedSession(Session):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    def record_commit(session):
        committed.append(session)

    try:
        with engine.connect() as connection:
            before = dict(
                connection.execute(text("SELECT * FROM proxmox_refresh_control")).mappings().one()
            )
        factory = sessionmaker(bind=engine, class_=TrackedSession, expire_on_commit=False)
        event.listen(engine, "before_cursor_execute", record_statement)
        event.listen(TrackedSession, "after_commit", record_commit)
        try:
            _initialize_case_seed(factory, owner)
        finally:
            event.remove(engine, "before_cursor_execute", record_statement)
            event.remove(TrackedSession, "after_commit", record_commit)
        assert len(created) == 2 and created[0] is not created[1]
        assert committed == [created[0]]
        writes = [
            sql
            for sql in statements
            if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        assert len(writes) == 1
        update = re.sub(r"\s+", " ", writes[0]).lower()
        assert update.startswith("update proxmox_refresh_control set ")
        assigned = update.split(" set ", 1)[1].split(" where ", 1)[0]
        assert {item.split("=", 1)[0].strip() for item in assigned.split(",")} == {
            "enabled",
            "owner_hash",
        }
        with engine.connect() as connection:
            after = dict(
                connection.execute(text("SELECT * FROM proxmox_refresh_control")).mappings().one()
            )
            assert {key for key in before if before[key] != after[key]} == {"enabled", "owner_hash"}
            assert after["id"] == 1 and after["enabled"] == 1 and after["owner_hash"] == owner
            assert connection.execute(text("SELECT COUNT(*) FROM audit_logs")).scalar_one() == 0
        with Session(engine) as old_setup:
            control_table = Table(
                "proxmox_refresh_control", MetaData(), autoload_with=old_setup.bind
            )
            with pytest.raises(
                IntegrityError, match="UNIQUE constraint failed: proxmox_refresh_control.id"
            ):
                old_setup.execute(
                    control_table.insert().values(id=1, enabled=True, owner_hash=owner)
                )
                old_setup.commit()
            old_setup.rollback()
    finally:
        engine.dispose()


@pytest.mark.parametrize("invalid_state", ["missing", "enabled", "owner", "audit"])
def test_case_migration_seed_rejects_invalid_state_without_repair(invalid_state: str) -> None:
    engine = _case_migration_seed_engine()
    statements: list[str] = []

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    try:
        # These mutations create local SQLite negative fixtures, never repair a live case.
        with engine.begin() as connection:
            if invalid_state == "missing":
                connection.execute(text("DELETE FROM proxmox_refresh_control"))
            elif invalid_state == "enabled":
                connection.execute(text("UPDATE proxmox_refresh_control SET enabled = 1"))
            elif invalid_state == "owner":
                connection.execute(
                    text("UPDATE proxmox_refresh_control SET owner_hash = :owner"),
                    {"owner": "a" * 64},
                )
        if invalid_state == "audit":
            with Session(engine) as setup:
                setup.add(
                    AuditLog(
                        action=control_module.CONTROL_AUDIT_ACTION,
                        object_type=control_module.CONTROL_OBJECT_TYPE,
                        result="SUCCESS",
                    )
                )
                setup.commit()
        with engine.connect() as connection:
            before = connection.execute(text("SELECT * FROM proxmox_refresh_control")).all()
            audits = connection.execute(text("SELECT COUNT(*) FROM audit_logs")).scalar_one()
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        event.listen(engine, "before_cursor_execute", record_statement)
        try:
            with pytest.raises(AssertionError):
                _initialize_case_seed(factory, "b" * 64)
        finally:
            event.remove(engine, "before_cursor_execute", record_statement)
        assert statements and all(sql.lstrip().upper().startswith("SELECT") for sql in statements)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT * FROM proxmox_refresh_control")).all() == before
            assert (
                connection.execute(text("SELECT COUNT(*) FROM audit_logs")).scalar_one() == audits
            )
    finally:
        engine.dispose()


def test_r1_peer_url_guard_binds_every_database_role_before_connect() -> None:
    target = _synthetic_mysql_target()
    peers = _synthetic_peer_urls()
    identities = _validate_peer_urls(peers, target)
    assert set(identities) == set(PEER_URL_VARS)
    assert {identity.schema for identity in identities.values()} == set(target["schemas"])
    assert all(
        identity.host == MYSQL_ALIAS and identity.port == MYSQL_PORT
        for identity in identities.values()
    )
    probes: list[str] = []
    _run_profile_b_target_gate(
        peers,
        target,
        lambda raw_url, **_kwargs: probes.append(raw_url),
    )
    assert len(probes) == len(PEER_URL_VARS)

    bad_urls = (
        peers[CASE_URL_VARS["M2"]].replace(MYSQL_ALIAS, "127.0.0.1"),
        peers[CASE_URL_VARS["M2"]].replace(":3306/", ":3307/"),
        peers[CASE_URL_VARS["M2"]].replace("?charset=utf8mb4", "?unix_socket=/tmp/mysql.sock"),
        peers[CASE_URL_VARS["M2"]].replace("_m2_case", "_m3a_case"),
    )
    for bad_url in bad_urls:
        with pytest.raises(CaseDatabaseTargetError):
            _parse_peer_url(CASE_URL_VARS["M2"], bad_url, target)
    peers_with_bad_url = dict(peers)
    peers_with_bad_url[CASE_URL_VARS["M2"]] = bad_urls[0]
    probes.clear()
    with pytest.raises(IsolationGuardError):
        _run_profile_b_target_gate(
            peers_with_bad_url,
            target,
            lambda raw_url, **_kwargs: probes.append(raw_url),
        )
    assert probes == []


def test_r1_alembic_binding_rejects_missing_or_wrong_target_without_upgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _synthetic_mysql_target()
    peers = _synthetic_peer_urls()
    raw_url = peers[CASE_URL_VARS["M2"]]
    config = Config()
    config.set_main_option("sqlalchemy.url", raw_url.replace("%", "%%"))
    upgrade = Mock()

    monkeypatch.delenv("APP_DATABASE_URL", raising=False)
    with pytest.raises(CaseDatabaseTargetError) as missing:
        _upgrade_case_schema(
            config,
            HEAD,
            case="M2",
            raw_url=None,
            target=target,
            expected_schema="fe01220_test_r1_m2_case",
            upgrade=upgrade,
        )
    assert missing.value.code == "PROFILE_B_DATABASE_URL_MISSING"

    wrong_url = raw_url.replace(MYSQL_ALIAS, "localhost")
    with pytest.raises(CaseDatabaseTargetError) as mismatch:
        _upgrade_case_schema(
            config,
            HEAD,
            case="M2",
            raw_url=wrong_url,
            target=target,
            expected_schema="fe01220_test_r1_m2_case",
            upgrade=upgrade,
        )
    assert mismatch.value.code == "PROFILE_B_DATABASE_URL_TARGET_MISMATCH"
    upgrade.assert_not_called()


def test_r1_alembic_binding_clears_cached_old_url_and_restores_after_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _synthetic_mysql_target()
    raw_url = _synthetic_peer_urls()[CASE_URL_VARS["M2"]]
    previous_url = "mysql+pymysql://old-user:old-password@old-host:3306/old_schema"
    monkeypatch.setenv("APP_DATABASE_URL", previous_url)
    get_settings.cache_clear()
    assert get_settings().database_url.get_secret_value() == previous_url
    config = Config()
    config.set_main_option("sqlalchemy.url", raw_url.replace("%", "%%"))

    def verify_bound_settings(_config: Config, _revision: str) -> None:
        assert get_settings().database_url.get_secret_value() == raw_url

    upgrade = Mock(side_effect=verify_bound_settings)
    _upgrade_case_schema(
        config,
        HEAD,
        case="M2",
        raw_url=raw_url,
        target=target,
        expected_schema="fe01220_test_r1_m2_case",
        upgrade=upgrade,
    )
    upgrade.assert_called_once_with(config, HEAD)
    assert os.environ["APP_DATABASE_URL"] == previous_url
    assert get_settings.cache_info().currsize == 0

    failing_upgrade = Mock(side_effect=RuntimeError("synthetic migration interruption"))
    with pytest.raises(RuntimeError, match="synthetic migration interruption"):
        _upgrade_case_schema(
            config,
            HEAD,
            case="M2",
            raw_url=raw_url,
            target=target,
            expected_schema="fe01220_test_r1_m2_case",
            upgrade=failing_upgrade,
        )
    failing_upgrade.assert_called_once_with(config, HEAD)
    assert os.environ["APP_DATABASE_URL"] == previous_url
    assert get_settings.cache_info().currsize == 0


def test_r1_mysql_connect_guard_checks_server_identity_before_migration_sql() -> None:
    target = _synthetic_mysql_target()
    expected_schema = "fe01220_test_r1_m2_case"

    class Cursor:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, statement: str) -> None:
            self.statements.append(statement)

        def fetchone(self) -> tuple[str, str, int]:
            return (str(target["server_uuid"]), expected_schema, MYSQL_PORT)

        def close(self) -> None:
            pass

    class DBAPIConnection:
        def __init__(self) -> None:
            self.cursor_value = Cursor()

        def cursor(self) -> Cursor:
            return self.cursor_value

    valid_connection = DBAPIConnection()
    _mysql_connect_guard(target, expected_schema)(valid_connection, object())
    assert valid_connection.cursor_value.statements == ["SELECT @@server_uuid, DATABASE(), @@port"]

    class WrongTargetCursor(Cursor):
        def fetchone(self) -> tuple[str, str, int]:
            return ("22222222-2222-4333-8444-555555555555", expected_schema, MYSQL_PORT)

    wrong_connection = DBAPIConnection()
    wrong_connection.cursor_value = WrongTargetCursor()
    with pytest.raises(CaseDatabaseTargetError) as error:
        _mysql_connect_guard(target, expected_schema)(wrong_connection, object())
    assert error.value.code == "MYSQL_SERVER_UUID_MISMATCH"
    assert wrong_connection.cursor_value.statements == ["SELECT @@server_uuid, DATABASE(), @@port"]


def test_r1_refusal_detector_requires_driver_error_and_refused_socket_cause() -> None:
    from pymysql.err import OperationalError

    refused = OperationalError(2003, "synthetic refused connection")
    refused.__cause__ = ConnectionRefusedError(errno.ECONNREFUSED, "synthetic")
    refused_metadata = _driver_failure_metadata(1, refused)
    assert set(refused_metadata) == {
        "factory",
        "driver_error_type",
        "driver_errno",
        "root_cause_type",
        "root_cause_errno",
    }
    observation = CliObservation(
        factory_calls=1,
        events=[],
        connections=[],
        writer_select_started=threading.Event(),
        verify_select_started=threading.Event(),
        mysql_error_codes=[],
        driver_failures=[refused_metadata],
        engines=[],
    )
    assert _is_expected_connection_refusal(observation, factory_index=1)
    assert not _is_expected_connection_refusal(observation, factory_index=2)

    timed_out = OperationalError(2003, "synthetic timeout")
    timed_out.__cause__ = TimeoutError(errno.ETIMEDOUT, "synthetic")
    observation.driver_failures = [_driver_failure_metadata(1, timed_out)]
    assert not _is_expected_connection_refusal(observation, factory_index=1)

    denied = OperationalError(1045, "synthetic authentication failure")
    observation.driver_failures = [_driver_failure_metadata(1, denied)]
    assert not _is_expected_connection_refusal(observation, factory_index=1)


def test_r1_nonquiescent_or_failed_cleanup_never_runs_schema_drop() -> None:
    class Worker:
        def __init__(self, alive: bool):
            self.alive = alive

        def is_alive(self) -> bool:
            return self.alive

    drop_schema = Mock()
    lifecycle = CaseLifecycle(worker_threads=[Worker(alive=True)])  # type: ignore[list-item]
    blockers = _run_if_case_quiescent(lifecycle, drop_schema)
    assert blockers == ["BACKGROUND_THREAD_ACTIVE"]
    drop_schema.assert_not_called()

    lifecycle.worker_threads = []
    lifecycle.active_connection_ids.add(77)
    blockers = _run_if_case_quiescent(lifecycle, drop_schema)
    assert blockers == ["DATABASE_CONNECTION_ACTIVE"]
    drop_schema.assert_not_called()

    lifecycle.active_connection_ids.clear()
    lifecycle.cleanup_allowed = False
    lifecycle.pending_reason = "M3B_WORKER_ALIVE_AFTER_BOUNDED_JOIN"
    blockers = _run_if_case_quiescent(lifecycle, drop_schema)
    assert blockers == ["M3B_WORKER_ALIVE_AFTER_BOUNDED_JOIN"]
    drop_schema.assert_not_called()

    lifecycle.cleanup_allowed = True
    lifecycle.pending_reason = None
    drop_schema.side_effect = RuntimeError("synthetic cleanup failure")
    with pytest.raises(RuntimeError, match="synthetic cleanup failure"):
        _run_if_case_quiescent(lifecycle, drop_schema)
    drop_schema.assert_called_once_with()


def test_r1_pending_cleanup_exit_keeps_original_blocker_evidence(
    tmp_path: Path,
) -> None:
    context = SimpleNamespace(run_id="11111111-2222-4333-8444-555555555555", evidence_dir=tmp_path)
    cleanup = Mock()

    class ActiveWorker:
        name = "fe01220-r1-stuck-worker"

        @staticmethod
        def is_alive() -> bool:
            return True

    blocked = CaseLifecycle(worker_threads=[ActiveWorker()])
    with pytest.raises(Exception, match="case is not quiescent"):
        _teardown_case_schema(context, "M3B", blocked, cleanup)
    cleanup.assert_not_called()
    pending_path = tmp_path / "fe01220-r1-m3b-pending-cleanup.json"
    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    assert pending["blockers"] == ["BACKGROUND_THREAD_ACTIVE"]
    assert pending["background_threads"] == [{"name": "fe01220-r1-stuck-worker", "alive": True}]

    failing = Mock(side_effect=RuntimeError("synthetic DDL interruption"))
    with pytest.raises(Exception, match="schema teardown failed"):
        _teardown_case_schema(context, "M3B-EXCEPTION", CaseLifecycle(), failing)
    failing.assert_called_once_with()
    pending_exception = json.loads(
        (tmp_path / "fe01220-r1-m3b-exception-pending-cleanup.json").read_text(encoding="utf-8")
    )
    assert pending_exception["blockers"] == ["SCHEMA_TEARDOWN_FAILED"]


def test_m2_real_commit_client_return_boundary_and_fresh_false_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context = _profile_b_context()
    with _disposable_case("M2") as case:
        assert _initial_state(case) == (True, case.owner_hash, 0)
        request = _install_attestation(tmp_path, monkeypatch)
        monkeypatch.setenv("APP_DATABASE_URL", case.url)
        observation = _observe_factory(monkeypatch, case=case)
        started = time.monotonic()
        with _commit_boundary(monkeypatch, after_server_commit=True) as commit_calls:
            exit_code = _run_cli(monkeypatch, request)
        elapsed = time.monotonic() - started
        output = capsys.readouterr().out
        _assert_cli_failure(
            output,
            code="CONTROL_COMMIT_UNKNOWN",
            fence="CONFIRMED_FALSE",
            owner=case.owner_hash,
        )
        owner_lines = [
            line for line in output.splitlines() if line.startswith("DRAIN_OWNER_ATTESTATION:")
        ]
        assert owner_lines == [f"DRAIN_OWNER_ATTESTATION: {case.owner_hash}"]
        assert exit_code == 1
        assert commit_calls == [True]
        assert observation.factory_calls == 2
        assert observation.events.index("dispose-1") < observation.events.index("factory-2")
        assert len(observation.connections) == 2
        assert observation.connections[0] is not observation.connections[1]
        assert _final_state(case) == (False, case.owner_hash, 1)

        stale_owner = case.owner_hash
        new_owner = hashlib.sha256(f"changed:{context.run_id}:{uuid.uuid4()}".encode()).hexdigest()
        with case.sessions() as change:
            control = change.get(ProxmoxRefreshControl, 1)
            assert control is not None
            control.owner_hash = new_owner
            change.commit()
        with case.sessions() as settle:
            result = settle_pending(
                settle,
                expected_owner=stale_owner,
                now=utcnow(),
                recovery=True,
                exit_confirmed=True,
                settings=None,
            )
            assert result == "OWNER_CHANGED"
            control = settle.get(ProxmoxRefreshControl, 1)
            assert control is not None and control.owner_hash == new_owner
            settle.rollback()
        assert _final_state(case) == (False, new_owner, 1)
        _record_case(
            tmp_path / "fe01220-r1-m2.json",
            context,
            case="M2",
            injection="PyMySQL Connection.commit after actual server COMMIT returns",
            reached=["writer_commit_sent", "writer_engine_disposed", "fresh_readback_false"],
            observation=observation,
            exit_code=exit_code,
            elapsed_seconds=elapsed,
            result="CONTROL_COMMIT_UNKNOWN_CONFIRMED_FALSE_OWNER_GATED",
        )


def test_m3a_writer_connection_refused_before_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context = _profile_b_context()
    with _disposable_case("M3A") as case:
        request = _install_attestation(tmp_path, monkeypatch)
        monkeypatch.setenv("APP_DATABASE_URL", case.url)
        refused = _refused_url(case, context)
        observation = _observe_factory(monkeypatch, case=case, url_by_factory={1: refused})
        started = time.monotonic()
        exit_code = _run_cli(monkeypatch, request)
        elapsed = time.monotonic() - started
        output = capsys.readouterr().out
        _assert_cli_failure(output, code="CONTROL_STATE_UNAVAILABLE", fence="UNKNOWN")
        assert exit_code == 1
        assert observation.factory_calls == 1
        assert _is_expected_connection_refusal(observation, factory_index=1)
        assert observation.writer_select_started.is_set() is False
        assert _final_state(case) == (True, case.owner_hash, 0)
        _record_case(
            tmp_path / "fe01220-r1-m3a.json",
            context,
            case="M3a",
            injection="writer engine points to the proof-bound internal refused endpoint",
            reached=["writer_connection_refused", "no_commit", "state_unchanged"],
            observation=observation,
            exit_code=exit_code,
            elapsed_seconds=elapsed,
            result="CONTROL_STATE_UNAVAILABLE_UNKNOWN",
        )


def _wait_m3b_worker_while_locked(
    *,
    runner: threading.Thread,
    writer_select_started: threading.Event,
    rollback: Callable[[], None],
    close: Callable[[], None],
    lifecycle: CaseLifecycle,
    started: float,
) -> None:
    work_deadline = started + 5.0
    case_deadline = started + 7.0
    failure: BaseException | None = None
    try:
        try:
            reached = writer_select_started.wait(
                timeout=max(0.0, min(started + 2.0, case_deadline) - time.monotonic())
            )
            if not reached:
                pytest.fail("HARNESS_FAILURE: M3b writer SELECT barrier was not reached")
            runner.join(timeout=max(0.0, work_deadline - time.monotonic()))
            completed_while_locked = not runner.is_alive()
            if not completed_while_locked or time.monotonic() > work_deadline:
                pytest.fail(
                    "HARNESS_FAILURE: M3b worker did not finish while locked by work deadline"
                )
        except BaseException as error:
            # Preserve the first failure before release, even if the worker later succeeds.
            failure = error
    finally:
        try:
            try:
                rollback()
            finally:
                try:
                    close()
                finally:
                    try:
                        runner.join(timeout=max(0.0, case_deadline - time.monotonic()))
                    finally:
                        if runner.is_alive():
                            lifecycle.cleanup_allowed = False
                            lifecycle.pending_reason = "M3B_WORKER_ALIVE_AFTER_BOUNDED_JOIN"
        except BaseException as error:
            if failure is None:
                failure = error
    if failure is not None:
        raise failure
    if runner.is_alive():
        pytest.fail("HARNESS_FAILURE: M3b worker remains active; schema teardown is prohibited")


@pytest.mark.parametrize(
    "scenario",
    [
        "locked_completion",
        "work_timeout",
        "select_missing",
        "still_active",
        "rollback_error",
        "timeout_rollback_error",
    ],
)
def test_m3b_lock_sync_order_and_bounded_failure(
    scenario: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real thread/event ordering with controlled time; this is not MySQL acceptance.
    clock = [100.0]
    events: list[str] = []
    select_requested = threading.Event()
    selected = threading.Event()
    may_finish = threading.Event()
    finished = threading.Event()
    released = threading.Event()
    result: dict[str, object] = {}
    normal = scenario in {"locked_completion", "rollback_error"}
    real_fail = pytest.fail

    def record_failure(reason: str) -> None:
        events.append("harness_failure")
        real_fail(reason)

    def worker() -> None:
        if select_requested.wait(timeout=1.0):
            selected.set()
        if may_finish.wait(timeout=1.0):
            result.update(exit_code=0 if released.is_set() else 1)
            if not released.is_set():
                result["mysql_error_codes"] = [1205]
            events.append("worker_finished")
        finished.set()

    thread = threading.Thread(target=worker, name="m3b-local-order-check")

    class SelectBarrier:
        def wait(self, timeout: float) -> bool:
            assert timeout == 2.0
            assert not released.is_set()
            if scenario == "select_missing":
                clock[0] += timeout
                return False
            clock[0] += 1.5
            select_requested.set()
            assert selected.wait(timeout=1.0)
            events.append("delayed_select")
            return True

    class WorkerHandle:
        name = thread.name

        def is_alive(self) -> bool:
            return thread.is_alive()

        def join(self, timeout: float) -> None:
            assert 0.0 <= timeout <= 7.0
            if not released.is_set():
                assert timeout == 3.5
                if normal:
                    may_finish.set()
                    assert finished.wait(timeout=1.0)
                    thread.join(timeout=1.0)
                    clock[0] = 103.6
                else:
                    clock[0] = 105.0
                events.append("work_join")
            else:
                assert timeout == pytest.approx(107.0 - clock[0])
                events.append("cleanup_join")
                if scenario == "still_active":
                    clock[0] += timeout
                else:
                    assert finished.wait(timeout=1.0)
                    thread.join(timeout=1.0)
                    clock[0] += 0.1

    handle = WorkerHandle()
    lifecycle = CaseLifecycle(worker_threads=[handle])  # type: ignore[list-item]

    def rollback() -> None:
        events.append("release")
        released.set()
        if not normal:
            assert events.index("harness_failure") < events.index("release")
        if scenario != "still_active":
            select_requested.set()
            may_finish.set()
        if scenario in {"rollback_error", "timeout_rollback_error"}:
            raise RuntimeError("synthetic rollback failure")

    def close() -> None:
        events.append("close")

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(pytest, "fail", record_failure)
    thread.start()
    try:
        arguments = dict(
            runner=handle,
            writer_select_started=SelectBarrier(),
            rollback=rollback,
            close=close,
            lifecycle=lifecycle,
            started=100.0,
        )
        if scenario == "locked_completion":
            _wait_m3b_worker_while_locked(**arguments)  # type: ignore[arg-type]
        elif scenario == "rollback_error":
            with pytest.raises(RuntimeError, match="synthetic rollback failure"):
                _wait_m3b_worker_while_locked(**arguments)  # type: ignore[arg-type]
        else:
            reason = "SELECT barrier" if scenario == "select_missing" else "work deadline"
            with pytest.raises(real_fail.Exception, match=reason):
                _wait_m3b_worker_while_locked(**arguments)  # type: ignore[arg-type]
        assert events.index("release") < events.index("close") < events.index("cleanup_join")
        if normal:
            assert events.index("delayed_select") < events.index("worker_finished")
            assert events.index("worker_finished") < events.index("release")
            assert result == {"exit_code": 1, "mysql_error_codes": [1205]}
        elif scenario != "still_active":
            assert events.index("release") < events.index("worker_finished")
            assert result == {"exit_code": 0}
        drop_schema = Mock()
        blockers = _run_if_case_quiescent(lifecycle, drop_schema)
        if scenario == "still_active":
            assert lifecycle.pending_reason == "M3B_WORKER_ALIVE_AFTER_BOUNDED_JOIN"
            assert "BACKGROUND_THREAD_ACTIVE" in blockers
            drop_schema.assert_not_called()
        else:
            assert blockers == []
            drop_schema.assert_called_once_with()
        assert clock[0] <= 107.0
    finally:
        select_requested.set()
        may_finish.set()
        thread.join(timeout=1.0)
        assert not thread.is_alive()


def test_m3b_writer_row_lock_timeout_uses_database_barrier_and_1205(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context = _profile_b_context()
    with _disposable_case("M3B") as case:
        blocker = case.engine.connect()
        blocker_tx = blocker.begin()
        blocker.exec_driver_sql(
            "SELECT id FROM proxmox_refresh_control WHERE id=1 FOR UPDATE"
        ).scalar_one()
        request = _install_attestation(tmp_path, monkeypatch)
        monkeypatch.setenv("APP_DATABASE_URL", case.url)
        observation = _observe_factory(monkeypatch, case=case)
        result_box: dict[str, int] = {}
        started = time.monotonic()

        def invoke_cli() -> None:
            result_box["exit_code"] = _run_cli(monkeypatch, request)

        runner = threading.Thread(target=invoke_cli, name="fe01220-r1-m3b-cli")
        case.lifecycle.worker_threads.append(runner)
        runner.start()
        _wait_m3b_worker_while_locked(
            runner=runner,
            writer_select_started=observation.writer_select_started,
            rollback=blocker_tx.rollback,
            close=blocker.close,
            lifecycle=case.lifecycle,
            started=started,
        )
        assert observation.writer_select_started.is_set(), "writer SELECT barrier was not reached"
        elapsed = time.monotonic() - started
        assert elapsed <= 7.0, "M3b exceeded the lock wait plus cleanup bound"
        output = capsys.readouterr().out
        exit_code = result_box.get("exit_code", -1)
        _assert_cli_failure(output, code="CONTROL_STATE_UNAVAILABLE", fence="UNKNOWN")
        assert exit_code == 1
        assert LOCK_TIMEOUT_CODE in observation.mysql_error_codes
        assert _final_state(case) == (True, case.owner_hash, 0)
        _record_case(
            tmp_path / "fe01220-r1-m3b.json",
            context,
            case="M3b",
            injection="dedicated SQLAlchemy transaction holds singleton row lock",
            reached=["blocker_lock_acquired", "writer_for_update_started", "mysql_1205"],
            observation=observation,
            exit_code=exit_code,
            elapsed_seconds=elapsed,
            result="CONTROL_STATE_UNAVAILABLE_UNKNOWN",
        )


def test_m3c_commit_not_sent_then_fresh_readback_confirms_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context = _profile_b_context()
    with _disposable_case("M3C") as case:
        request = _install_attestation(tmp_path, monkeypatch)
        monkeypatch.setenv("APP_DATABASE_URL", case.url)
        observation = _observe_factory(monkeypatch, case=case)
        started = time.monotonic()
        with _commit_boundary(monkeypatch, after_server_commit=False) as commit_calls:
            exit_code = _run_cli(monkeypatch, request)
        elapsed = time.monotonic() - started
        output = capsys.readouterr().out
        _assert_cli_failure(output, code="CONTROL_COMMIT_UNKNOWN", fence="CONFIRMED_TRUE")
        assert exit_code == 1
        assert commit_calls == [False]
        assert observation.factory_calls == 2
        assert _final_state(case) == (True, case.owner_hash, 0)
        _record_case(
            tmp_path / "fe01220-r1-m3c.json",
            context,
            case="M3c",
            injection="PyMySQL Connection.commit raises before sending COMMIT",
            reached=["commit_started", "no_commit_sent", "fresh_readback_true"],
            observation=observation,
            exit_code=exit_code,
            elapsed_seconds=elapsed,
            result="CONTROL_COMMIT_UNKNOWN_CONFIRMED_TRUE",
        )


def test_m3d_postcommit_readback_row_lock_timeout_keeps_primary_code_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context = _profile_b_context()
    with _disposable_case("M3D") as case:
        request = _install_attestation(tmp_path, monkeypatch)
        monkeypatch.setenv("APP_DATABASE_URL", case.url)
        blocker_state: dict[str, Any] = {}

        def before_factory(index: int) -> None:
            if index == 2:
                connection = case.engine.connect()
                transaction = connection.begin()
                connection.exec_driver_sql(
                    "SELECT id FROM proxmox_refresh_control WHERE id=1 FOR UPDATE"
                ).scalar_one()
                blocker_state.update(connection=connection, transaction=transaction)

        observation = _observe_factory(monkeypatch, case=case, before_factory=before_factory)
        started = time.monotonic()
        try:
            with _commit_boundary(monkeypatch, after_server_commit=True) as commit_calls:
                exit_code = _run_cli(monkeypatch, request)
        finally:
            transaction = blocker_state.get("transaction")
            connection = blocker_state.get("connection")
            if transaction is not None:
                transaction.rollback()
            if connection is not None:
                connection.close()
        elapsed = time.monotonic() - started
        output = capsys.readouterr().out
        _assert_cli_failure(output, code="CONTROL_COMMIT_UNKNOWN", fence="UNKNOWN")
        assert exit_code == 1
        assert commit_calls == [True]
        assert observation.factory_calls == 2
        assert observation.verify_select_started.is_set()
        assert LOCK_TIMEOUT_CODE in observation.mysql_error_codes
        assert elapsed <= 7.0, "M3d exceeded the lock wait plus cleanup bound"
        assert _final_state(case) == (False, case.owner_hash, 1)
        _record_case(
            tmp_path / "fe01220-r1-m3d.json",
            context,
            case="M3d",
            injection=(
                "SQLAlchemy row-lock barrier between writer disposal and real read_fence SELECT"
            ),
            reached=["writer_commit_sent", "verification_row_locked", "verify_select_1205"],
            observation=observation,
            exit_code=exit_code,
            elapsed_seconds=elapsed,
            result="CONTROL_COMMIT_UNKNOWN_FENCE_UNKNOWN",
        )


def test_m3e_postcommit_verification_connection_refused_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context = _profile_b_context()
    with _disposable_case("M3E") as case:
        request = _install_attestation(tmp_path, monkeypatch)
        monkeypatch.setenv("APP_DATABASE_URL", case.url)
        refused = _refused_url(case, context)
        observation = _observe_factory(monkeypatch, case=case, url_by_factory={2: refused})
        started = time.monotonic()
        with _commit_boundary(monkeypatch, after_server_commit=True) as commit_calls:
            exit_code = _run_cli(monkeypatch, request)
        elapsed = time.monotonic() - started
        output = capsys.readouterr().out
        _assert_cli_failure(output, code="CONTROL_COMMIT_UNKNOWN", fence="UNKNOWN")
        assert exit_code == 1
        assert commit_calls == [True]
        assert observation.factory_calls == 2
        assert observation.events.index("dispose-1") < observation.events.index("factory-2")
        assert _is_expected_connection_refusal(observation, factory_index=2)
        assert len(observation.connections) == 1
        assert _final_state(case) == (False, case.owner_hash, 1)
        _record_case(
            tmp_path / "fe01220-r1-m3e.json",
            context,
            case="M3e",
            injection="only the second factory uses the proof-bound internal refused endpoint",
            reached=[
                "writer_commit_sent",
                "writer_engine_disposed",
                "verification_connect_refused",
            ],
            observation=observation,
            exit_code=exit_code,
            elapsed_seconds=elapsed,
            result="CONTROL_COMMIT_UNKNOWN_FENCE_UNKNOWN",
        )
