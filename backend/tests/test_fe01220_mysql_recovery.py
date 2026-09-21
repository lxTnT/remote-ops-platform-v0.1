"""FE-012-20 R1 disposable-MySQL recovery assets.

M1 remains the existing
test_fe01220_control.py::test_mysql84_versioned_control_concurrency_asset.
This module adds M2 and M3a-e only. Every live case requires a separate
pre-created schema and credential supplied by the isolated execution window.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fixtures.fe01220_isolated.guard import (
    FROZEN_SOURCE_SHA,
    IsolationContext,
    IsolationGuardError,
    load_authorized_profile,
    verify_proof_hashes,
)
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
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
PREFLIGHT_URL_VARS = (
    "FE01220_R1_BACKEND_PREFLIGHT_URL",
    "FE01220_R1_GATEWAY_PREFLIGHT_URL",
)
CASE_URL_VARS = {
    "M2": "FE01220_R1_MYSQL_URL_M2",
    "M3A": "FE01220_R1_MYSQL_URL_M3A",
    "M3B": "FE01220_R1_MYSQL_URL_M3B",
    "M3C": "FE01220_R1_MYSQL_URL_M3C",
    "M3D": "FE01220_R1_MYSQL_URL_M3D",
    "M3E": "FE01220_R1_MYSQL_URL_M3E",
}
PEER_URL_VARS = ("FE01220_MYSQL_URL", *CASE_URL_VARS.values(), *PREFLIGHT_URL_VARS)
LOCK_TIMEOUT_CODE = 1205
_CASE_SCHEMA = re.compile(r"^fe01220_test_r1_(m2|m3[a-e])_[a-z0-9_]+$")


@dataclass
class MysqlCase:
    name: str
    url: str
    engine: Engine
    sessions: sessionmaker[Session]
    owner_hash: str


@dataclass
class CliObservation:
    factory_calls: int
    events: list[str]
    connections: list[object]
    writer_select_started: threading.Event
    verify_select_started: threading.Event
    mysql_error_codes: list[int | str]
    engines: list[Engine]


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


def _schema_identities() -> dict[str, tuple[str, str]]:
    missing = [name for name in PEER_URL_VARS if not os.getenv(name)]
    if missing:
        pytest.skip("isolated runner did not assign every exclusive schema credential")
    identities: dict[str, tuple[str, str]] = {}
    users: set[str] = set()
    schemas: set[str] = set()
    for name in PEER_URL_VARS:
        try:
            url = make_url(os.environ[name])
        except Exception:
            pytest.fail("one disposable schema URL could not be parsed")
        if url.get_backend_name() != "mysql" or not url.database or not url.username:
            pytest.fail("a disposable schema URL did not identify a MySQL schema user")
        identity = (str(url.host or ""), str(url.database))
        if identity in identities.values() or url.database in schemas:
            pytest.fail("M1, M2/M3, and preflight schemas must be distinct")
        if url.username in users:
            pytest.fail("each disposable schema must use its dedicated schema credential")
        users.add(url.username)
        schemas.add(str(url.database))
        identities[name] = identity
    return identities


@contextlib.contextmanager
def _disposable_case(case: str) -> Iterator[MysqlCase]:
    context = _profile_b_context()
    identities = _schema_identities()
    variable = CASE_URL_VARS[case]
    raw_url = os.getenv(variable, "")
    if not raw_url:
        pytest.skip(f"{variable} is required for this case")
    try:
        url = make_url(raw_url)
    except Exception:
        pytest.fail("case database URL could not be parsed")
    schema_match = _CASE_SCHEMA.fullmatch(url.database or "")
    if (
        url.get_backend_name() != "mysql"
        or schema_match is None
        or schema_match.group(1) != case.lower()
    ):
        pytest.fail("case database name is outside its disposable R1 schema prefix")
    if (str(url.host or ""), str(url.database)) != identities[variable]:
        pytest.fail("case database identity changed after peer-schema checks")

    engine = create_engine(
        raw_url,
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
        pool_timeout=2,
    )
    owned = False
    owner_hash = hashlib.sha256(f"{context.run_id}:{case}:{uuid.uuid4()}".encode()).hexdigest()
    try:
        with engine.connect() as connection:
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
        command.upgrade(config, HEAD)
        sessions = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
        with sessions() as setup:
            setup.add(ProxmoxRefreshControl(id=1, enabled=True, owner_hash=owner_hash))
            setup.commit()
        yield MysqlCase(case, raw_url, engine, sessions, owner_hash)
    finally:
        if owned:
            Base.metadata.drop_all(engine)
            with engine.begin() as connection:
                connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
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
            args = getattr(original_error, "args", ())
            if args:
                try:
                    observation.mysql_error_codes.append(int(args[0]))
                except (TypeError, ValueError):
                    observation.mysql_error_codes.append(str(args[0]))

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


def test_m2_real_commit_client_return_boundary_and_fresh_false_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context = _profile_b_context()
    with _disposable_case("M2") as case:
        assert _initial_state(case) == (True, case.owner_hash, 0)
        request = _install_attestation(tmp_path, monkeypatch)
        monkeypatch.setenv("APP_DATABASE_URL", case.url)
        observation = _observe_factory(monkeypatch)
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
        observation = _observe_factory(monkeypatch, url_by_factory={1: refused})
        started = time.monotonic()
        exit_code = _run_cli(monkeypatch, request)
        elapsed = time.monotonic() - started
        output = capsys.readouterr().out
        _assert_cli_failure(output, code="CONTROL_STATE_UNAVAILABLE", fence="UNKNOWN")
        assert exit_code == 1
        assert observation.factory_calls == 1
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
        observation = _observe_factory(monkeypatch)
        result_box: dict[str, int] = {}
        started = time.monotonic()
        lock_deadline = started + 2.0
        case_deadline = started + 7.0

        def invoke_cli() -> None:
            result_box["exit_code"] = _run_cli(monkeypatch, request)

        runner = threading.Thread(target=invoke_cli, name="fe01220-r1-m3b-cli", daemon=True)
        runner.start()
        try:
            reached = observation.writer_select_started.wait(
                timeout=max(0.0, lock_deadline - time.monotonic())
            )
            if reached:
                runner.join(timeout=max(0.0, lock_deadline - time.monotonic()))
        finally:
            try:
                blocker_tx.rollback()
            finally:
                try:
                    blocker.close()
                finally:
                    runner.join(timeout=max(0.0, case_deadline - time.monotonic()))
        assert observation.writer_select_started.is_set(), "writer SELECT barrier was not reached"
        assert not runner.is_alive(), (
            "writer did not return within the 2s database timeout plus cleanup margin"
        )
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
        observation = _observe_factory(monkeypatch)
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

        observation = _observe_factory(monkeypatch, before_factory=before_factory)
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
        observation = _observe_factory(monkeypatch, url_by_factory={2: refused})
        started = time.monotonic()
        with _commit_boundary(monkeypatch, after_server_commit=True) as commit_calls:
            exit_code = _run_cli(monkeypatch, request)
        elapsed = time.monotonic() - started
        output = capsys.readouterr().out
        _assert_cli_failure(output, code="CONTROL_COMMIT_UNKNOWN", fence="UNKNOWN")
        assert exit_code == 1
        assert commit_calls == [True]
        assert observation.factory_calls == 2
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
