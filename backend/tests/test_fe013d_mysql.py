"""Opt-in FE-013D MySQL 8.4 transaction and fence probes.

These tests are deliberately separate from the normal SQLite suite.  They
only run when ``FE013D_TEST_MYSQL_URL`` is explicitly supplied and validated
as a loopback ``mysql+pymysql`` URL targeting ``fe013d_test_*``.  The fixture
owns an initially empty disposable schema, exercises the real 0025 to 0026
migration with synthetic legacy provenance, then runs the transaction probes
against the resulting head and drops only that schema after the module
completes.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import Response
from pydantic import SecretStr
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

TOOLS_ROOT = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from alembic import command
from app.api.errors import AppError
from app.api.resource_onboarding import (
    ResourceOnboardingCreateRequest,
    UpdateCredentials,
    create_onboarding_operation,
)
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleMaintenanceFence,
    Hospital,
    RemoteEnvironment,
    ResourceOnboardingOperation,
    ResourceOnboardingStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePool,
    WorkspacePolicy,
    utcnow,
)
from app.onboarding_contract import OnboardingMode
from app.proxmox.provider import ProxmoxStatus, ProxmoxVmSnapshot
from app.proxmox.schema_contract import require_backend_control_schema
from app.registration_source import RegistrationSource, selection_marker
from app.api.workspaces import WorkspaceInstanceCreate, create_workspace_instance
from app.workspaces.onboarding import (
    assert_new_activity_allowed,
    begin_maintenance,
    complete_registration,
    confirm_operation,
    create_operation,
    end_maintenance,
    inspect_operation,
    submit_credentials,
)
from app.workspaces.registration import register_workspace_instance_in_transaction
from app.workspaces.service import acquire_lease
from runtime_release.schema_native import NativeSchemaTransition
from runtime_release.schema_versions import BACKEND_0025, BACKEND_0026

pytestmark = pytest.mark.skipif(
    not os.getenv("FE013D_TEST_MYSQL_URL"),
    reason="FE013D_TEST_MYSQL_URL is required for the isolated MySQL 8.4 probe",
)

_DB_NAME = re.compile(r"fe013d_test_[a-z0-9_]+\Z")
_LOOPBACK_NAMES = {"localhost", "localhost.localdomain"}
_MARKER = "a" * 64
_SOURCE25_NODE = "fe013d-source25-node"
_SOURCE25_MARKER = "11111111-2222-4333-8444-555555555555"
_SOURCE25_SCHEMA: dict[str, Any] | None = None
_SOURCE25_DIGEST: dict[str, Any] | None = None
_SOURCE25_QUERIES: tuple[str, ...] = ()
_PREFLIGHT_PATH = (
    Path(__file__).resolve().parents[2]
    / "deploy/p2-003/scripts/fe012-21-contract-preflight.sh"
)


@dataclass(frozen=True)
class Seed:
    user_id: UUID
    hospital_id: UUID
    pool_id: UUID


def _validated_mysql_url() -> str:
    raw = os.getenv("FE013D_TEST_MYSQL_URL")
    if not raw:
        pytest.skip("FE013D_TEST_MYSQL_URL is required for the isolated MySQL 8.4 probe")
    try:
        url = make_url(raw)
    except Exception as exc:  # pragma: no cover - malformed opt-in only
        pytest.fail(f"FE013D_TEST_MYSQL_URL is malformed: {type(exc).__name__}")
    if url.drivername != "mysql+pymysql":
        pytest.fail("FE013D_TEST_MYSQL_URL must use mysql+pymysql")
    host = (url.host or "").strip().lower()
    loopback = host in _LOOPBACK_NAMES
    if not loopback:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
    if not loopback:
        pytest.fail("FE013D_TEST_MYSQL_URL must target a loopback host")
    if not _DB_NAME.fullmatch(url.database or ""):
        pytest.fail("FE013D_TEST_MYSQL_URL must target a fe013d_test_* database")
    return raw


def _assert_empty_mysql_schema(connection: Any) -> None:
    version = str(connection.scalar(text("SELECT VERSION()")))
    assert version.startswith("8.4."), f"FE013D probe requires MySQL 8.4, observed {version!r}"
    assert not inspect(connection).get_table_names(), "isolated FE013D database must start empty"


def _drop_owned_schema(engine: Engine) -> None:
    Base.metadata.drop_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))


def _mysql_tsv(connection: Any, query: str) -> bytes:
    """Run the fixed native-consumer statements directly on the test DB."""

    lines: list[str] = []
    for statement in query.split(";"):
        statement = statement.strip()
        if not statement:
            continue
        result = connection.exec_driver_sql(statement)
        if not result.returns_rows:
            continue
        for row in result.fetchall():
            lines.append("\t".join("" if value is None else str(value) for value in row))
    return ("\n".join(lines) + ("\n" if lines else "")).encode()


def _native_mysql_probe(connection: Any, source_head: str, directory: Path):
    """Bind NativeSchemaTransition's fixed SQL reader to the real MySQL DB."""

    directory.mkdir(parents=True, exist_ok=True)
    probe = object.__new__(NativeSchemaTransition)
    probe.source_head = source_head
    probe.directory = directory
    queries: list[str] = []

    def sql(query: str) -> bytes:
        queries.append(query)
        return _mysql_tsv(connection, query)

    def run(args, *, timeout=120, stdout=None):
        del timeout
        query = str(args[-1])
        payload = _mysql_tsv(connection, query)
        if stdout is not None:
            stdout.write(payload)
            return b""
        return payload

    probe.sql = sql
    probe.mysql_argv = lambda query: [query]
    probe.run = run
    return probe, queries


def _embedded_schema_body(scope: str) -> str:
    source = _PREFLIGHT_PATH.read_text(encoding="utf-8")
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
        raise ValueError(scope)
    end = source.index("\nPY\n", start)
    return source[start:end]


def _run_embedded_backend_preflight(
    scope: str,
    database_url: str,
    marker: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("FE012_21_PREFLIGHT_MARKER", str(marker))
    if scope == "service":
        monkeypatch.setenv("APP_DATABASE_URL", database_url)
        monkeypatch.delenv("GATEWAY_DATABASE_URL", raising=False)
        monkeypatch.setenv("FE012_21_EVENT_CAPABILITIES", "v1,receipt,manual_hold")
    else:
        monkeypatch.setenv("FE012_21_HOST_ROLE", "backend")
        monkeypatch.setenv("FE012_21_HOST_DATABASE_URL", database_url)
    try:
        exec(compile(_embedded_schema_body(scope), str(_PREFLIGHT_PATH), "exec"), {})
    except SystemExit as exc:
        assert exc.code == 0, f"{scope} embedded schema preflight exited {exc.code!r}"


def _seed_source25_instance(engine: Engine) -> None:
    suffix = uuid4().hex
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    with factory() as session:
        user = User(
            feishu_user_id=f"fe013d-source25-user-{suffix}",
            name="FE013D source25 synthetic administrator",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
        hospital = Hospital(
            external_hospital_id=f"fe013d-source25-hospital-{suffix}",
            feishu_record_id=f"fe013d-source25-record-{suffix}",
            name="FE013D source25 synthetic hospital",
            source_status="ACTIVE",
        )
        pool = WorkspacePool(
            name=f"FE013D source25 synthetic pool {suffix}",
            pool_type="SHARED",
            compatibility_key="source25-compatibility",
            enabled=True,
        )
        session.add_all([user, hospital, pool])
        session.flush()
        session.add(
            WorkspaceInstance(
                id=uuid4(),
                pool_id=pool.id,
                proxmox_node=_SOURCE25_NODE,
                proxmox_vm_id=25_026,
                vm_name="FE013D source25 synthetic VM",
                compatibility_key="source25-compatibility",
                guacamole_connection_id="source25-cid",
                registration_source_marker=_SOURCE25_MARKER,
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status="RUNNING",
                proxmox_last_synced_at=utcnow(),
            )
        )
        session.commit()


@pytest.fixture(scope="module")
def mysql_factory(tmp_path_factory) -> sessionmaker[Session]:
    raw = _validated_mysql_url()
    engine = create_engine(
        raw,
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
        pool_size=8,
        max_overflow=4,
    )
    owned = False
    settings_patch = pytest.MonkeyPatch()
    try:
        with engine.connect() as connection:
            _assert_empty_mysql_schema(connection)
        owned = True

        # Alembic's env.py intentionally reads APP_DATABASE_URL.  Replace the
        # test process default only after the explicit FE013D URL guard passed.
        settings_patch.setenv("APP_DATABASE_URL", raw)
        get_settings.cache_clear()
        root = Path(__file__).resolve().parents[1]
        config = Config(str(root / "alembic.ini"))
        config.set_main_option("script_location", str(root / "alembic"))
        assert ScriptDirectory.from_config(config).get_heads()
        command.upgrade(config, BACKEND_0025)
        _seed_source25_instance(engine)
        native_directory = tmp_path_factory.mktemp("fe013d-native-schema")
        with engine.connect() as connection:
            probe, source_queries = _native_mysql_probe(
                connection, BACKEND_0025, native_directory
            )
            global _SOURCE25_SCHEMA, _SOURCE25_DIGEST, _SOURCE25_QUERIES
            _SOURCE25_SCHEMA = probe.schema()
            _SOURCE25_DIGEST = probe.data_digest()
            _SOURCE25_QUERIES = tuple(source_queries)
        command.upgrade(config, "head")
        yield sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    finally:
        if owned:
            _drop_owned_schema(engine)
        settings_patch.undo()
        get_settings.cache_clear()
        engine.dispose()


def _seed(factory: sessionmaker[Session]) -> Seed:
    suffix = uuid4().hex
    with factory() as session:
        user = User(
            feishu_user_id=f"fe013d-user-{suffix}",
            name="FE013D synthetic administrator",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
        hospital = Hospital(
            external_hospital_id=f"fe013d-hospital-{suffix}",
            feishu_record_id=f"fe013d-record-{suffix}",
            name="FE013D synthetic hospital",
            source_status="ACTIVE",
        )
        pool = WorkspacePool(
            name=f"FE013D synthetic pool {suffix}",
            pool_type="SHARED",
            compatibility_key="synthetic-compatibility",
            enabled=True,
        )
        session.add_all([user, hospital, pool])
        session.commit()
        return Seed(user.id, hospital.id, pool.id)


def _create_operation(
    factory: sessionmaker[Session],
    seed: Seed,
    *,
    operation_key: UUID | None = None,
    vm_id: int | None = None,
    node: str | None = None,
    compatibility_key: str | None = None,
) -> ResourceOnboardingOperation:
    with factory() as session:
        return create_operation(
            session,
            actor_user_id=seed.user_id,
            operation_key=operation_key or uuid4(),
            mode=OnboardingMode.CREATE,
            proxmox_node=node or f"fe013d-node-{uuid4().hex[:12]}",
            proxmox_vm_id=vm_id or 10_000 + int(uuid4().hex[:6], 16),
            pve_selection_marker=_MARKER,
            pool_id=seed.pool_id,
            dedicated_environment_id=None,
            compatibility_key=compatibility_key,
            instance_id=None,
            retry_of=None,
        )


def _set_credentials_received(factory: sessionmaker[Session], operation_id: UUID) -> None:
    with factory() as session:
        operation = session.get(ResourceOnboardingOperation, operation_id)
        assert operation is not None
        operation.credentials_received = True
        session.commit()


def _seed_legacy_activity(factory: sessionmaker[Session], seed: Seed) -> dict[str, UUID]:
    """Create an inactive lease graph that a thread can activate after taking the fence."""

    now = utcnow()
    suffix = uuid4().hex[:12]
    with factory() as session:
        environment = RemoteEnvironment(
            id=uuid4(),
            hospital_id=seed.hospital_id,
            name=f"FE013D activity environment {suffix}",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=seed.pool_id,
            status="ENABLED",
        )
        instance = WorkspaceInstance(
            id=uuid4(),
            pool_id=seed.pool_id,
            proxmox_node=f"fe013d-activity-node-{suffix}",
            proxmox_vm_id=60_000 + int(suffix[:5], 16),
            vm_name=f"FE013D activity VM {suffix}",
            compatibility_key="synthetic-compatibility",
            guacamole_connection_id=f"activity-cid-{suffix}",
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        lease = WorkspaceLease(
            id=uuid4(),
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=seed.user_id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=now - timedelta(minutes=5),
            expected_end_at=now + timedelta(hours=1),
            released_at=now,
            release_reason="synthetic-prepared-activity",
        )
        session.add_all([environment, instance, lease])
        session.commit()
        return {
            "environment_id": environment.id,
            "instance_id": instance.id,
            "lease_id": lease.id,
        }


def _activate_legacy_activity(
    session: Session, activity: dict[str, UUID], *, now=None
) -> None:
    current = now or utcnow()
    lease = session.get(WorkspaceLease, activity["lease_id"])
    instance = session.get(WorkspaceInstance, activity["instance_id"])
    assert lease is not None and instance is not None
    lease.status = WorkspaceLeaseStatus.LEASED
    lease.released_at = None
    lease.release_reason = None
    instance.status = WorkspaceInstanceStatus.LEASED
    session.add(
        WorkspaceLeaseSlot(
            workspace_instance_id=instance.id,
            lease_id=lease.id,
        )
    )
    session.add(
        GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash="a" * 64,
            request_fingerprint="b" * 64,
            connection_id=instance.guacamole_connection_id or "activity-cid",
            launch_reference=f"remote-launch:activity-{uuid4()}",
            status=GuacamoleLaunchIntentStatus.PENDING,
            attempts=1,
            expires_at=current + timedelta(minutes=5),
        )
    )
    session.flush()


def _cleanup_mysql_case(
    factory: sessionmaker[Session],
    operation_id: UUID,
    activity: dict[str, UUID] | None = None,
) -> None:
    """Remove only rows created by one concurrency case."""

    with factory() as session:
        fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
        if fence is not None and fence.holder_operation_id == operation_id:
            fence.phase = "IDLE"
            fence.holder_operation_id = None
            fence.released_at = utcnow()
        if activity is not None:
            lease_id = activity["lease_id"]
            session.query(GuacamoleLaunchIntent).filter_by(lease_id=lease_id).delete(
                synchronize_session=False
            )
            session.query(WorkspaceLeaseSlot).filter_by(lease_id=lease_id).delete(
                synchronize_session=False
            )
            session.query(WorkspaceLease).filter_by(id=lease_id).delete(
                synchronize_session=False
            )
            session.query(WorkspaceInstance).filter_by(
                id=activity["instance_id"]
            ).delete(synchronize_session=False)
            session.query(RemoteEnvironment).filter_by(
                id=activity["environment_id"]
            ).delete(synchronize_session=False)
        session.query(AuditLog).filter(AuditLog.object_id == operation_id).delete(
            synchronize_session=False
        )
        session.query(ResourceOnboardingOperation).filter(
            ResourceOnboardingOperation.id == operation_id
        ).delete(synchronize_session=False)
        session.commit()


def _bounded_parallel(calls: list[Callable[[], Any]]) -> list[Any]:
    barrier = threading.Barrier(len(calls), timeout=15)

    def invoke(call):
        barrier.wait()
        return call()

    with ThreadPoolExecutor(max_workers=len(calls)) as executor:
        futures = [executor.submit(invoke, call) for call in calls]
        return [future.result(timeout=30) for future in futures]


def test_mysql_25_to_26_preserves_source_marker_and_native_digest(
    mysql_factory: sessionmaker[Session], monkeypatch, tmp_path
) -> None:
    assert _SOURCE25_SCHEMA == {
        "head": BACKEND_0025,
        "marker": "nullable-varchar36-default-null",
    }
    assert _SOURCE25_DIGEST is not None
    engine = mysql_factory.kw["bind"]
    for query in _SOURCE25_QUERIES:
        assert not re.search(
            r"\b(?:from|join)\s+`?(?:resource_onboarding_operations|guacamole_maintenance_fence)\b",
            query,
            re.IGNORECASE,
        ), query

    with mysql_factory() as session:
        before_marker = session.scalar(
            text(
                "SELECT registration_source_marker FROM workspace_instances "
                "WHERE proxmox_node=:node AND proxmox_vm_id=:vm"
            ),
            {"node": _SOURCE25_NODE, "vm": 25_026},
        )
        assert before_marker == _SOURCE25_MARKER

    with engine.connect() as connection:
        probe, target_queries = _native_mysql_probe(
            connection, BACKEND_0026, tmp_path / "target26"
        )
        target_state = probe.schema()
        assert target_state == {
            "head": BACKEND_0026,
            "marker": "nullable-varchar36-default-null",
        }
        after_digest = probe.data_digest()
        assert _SOURCE25_DIGEST is not None
        assert after_digest == _SOURCE25_DIGEST
        assert "resource_onboarding_operations" in "\n".join(target_queries)
        assert "guacamole_maintenance_fence" in "\n".join(target_queries)

    with engine.connect() as connection:
        require_backend_control_schema(inspect(connection), connection, BACKEND_0026)
    database_url = engine.url.render_as_string(hide_password=False)
    _run_embedded_backend_preflight(
        "service", database_url, tmp_path / "service-schema.ready", monkeypatch
    )
    _run_embedded_backend_preflight(
        "host", database_url, tmp_path / "host-schema.ready", monkeypatch
    )

    with mysql_factory() as session:
        assert session.scalar(
            text("SELECT COUNT(*) FROM resource_onboarding_operations")
        ) == 0
        fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
        assert fence is not None
        assert fence.generation == 0
        assert fence.phase == "IDLE"
        assert fence.holder_operation_id is None
        after_marker = session.scalar(
            text(
                "SELECT registration_source_marker FROM workspace_instances "
                "WHERE proxmox_node=:node AND proxmox_vm_id=:vm"
            ),
            {"node": _SOURCE25_NODE, "vm": 25_026},
        )
        assert after_marker == _SOURCE25_MARKER


def test_mysql_same_actor_key_is_one_operation_and_secret_free(
    mysql_factory: sessionmaker[Session],
) -> None:
    seed = _seed(mysql_factory)
    key = uuid4()
    node = f"fe013d-key-node-{uuid4().hex[:10]}"
    vm_id = 20_001 + int(uuid4().hex[:6], 16)

    def create_same_key():
        return _create_operation(
            mysql_factory,
            seed,
            operation_key=key,
            vm_id=vm_id,
            node=node,
        )

    results = _bounded_parallel([create_same_key, create_same_key])
    assert {item.id for item in results} == {results[0].id}
    assert all(item.compatibility_key == "synthetic-compatibility" for item in results)

    with mysql_factory() as session:
        conflict = None
        try:
            create_operation(
                session,
                actor_user_id=seed.user_id,
                operation_key=key,
                mode=OnboardingMode.CREATE,
                proxmox_node=node,
                proxmox_vm_id=vm_id + 1,
                pve_selection_marker=_MARKER,
                pool_id=seed.pool_id,
                dedicated_environment_id=None,
                compatibility_key=None,
                instance_id=None,
                retry_of=None,
            )
        except AppError as exc:
            conflict = exc
        assert conflict is not None
        assert conflict.code == "CREDENTIAL_INPUT_CONFLICT"


def test_mysql_submit_rpc_relocks_after_api_transaction_is_closed(
    mysql_factory: sessionmaker[Session],
) -> None:
    """Both new and same-key API branches release before the independent RPC lock."""

    seed = _seed(mysql_factory)

    def exercise(
        session: Session, operation: ResourceOnboardingOperation
    ) -> dict[str, Any]:
        observed: dict[str, Any] = {}
        api_session_holder: dict[str, Session] = {}

        class LockProbeRpc:
            def submit(self, operation_id: UUID, _credentials: dict[str, Any]):
                with mysql_factory() as rpc_session:
                    rpc_session.execute(text("SET SESSION innodb_lock_wait_timeout=2"))
                    observed["api_transaction_open"] = api_session_holder["session"].in_transaction()
                    observed["row"] = rpc_session.scalar(
                        select(ResourceOnboardingOperation.id)
                        .where(ResourceOnboardingOperation.id == operation_id)
                        .with_for_update()
                    )
                    return {
                        "accepted": True,
                        "operation_id": str(operation_id),
                        "status": "QUEUED",
                        "stage": "ACCEPTED",
                        "reason_code": "NONE",
                        "sequence": 0,
                        "credentials_received": True,
                    }

        api_session_holder["session"] = session
        accepted = submit_credentials(
            session,
            operation_id=operation.id,
            credentials={"hostname": "synthetic", "password": "synthetic"},
            rpc=LockProbeRpc(),
        )
        assert accepted.id == operation.id
        assert accepted.credentials_received is True
        assert accepted.status == ResourceOnboardingStatus.QUEUED
        return observed

    first_key = uuid4()
    with mysql_factory() as session:
        first = create_operation(
            session,
            actor_user_id=seed.user_id,
            operation_key=first_key,
            mode=OnboardingMode.CREATE,
            proxmox_node="fe013d-first-api-branch",
            proxmox_vm_id=21_001,
            pve_selection_marker=_MARKER,
            pool_id=seed.pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        assert exercise(session, first) == {"api_transaction_open": False, "row": first.id}

    replay_key = uuid4()
    replay_original = _create_operation(mysql_factory, seed, operation_key=replay_key, vm_id=21_002)
    with mysql_factory() as session:
        replay = create_operation(
            session,
            actor_user_id=seed.user_id,
            operation_key=replay_key,
            mode=OnboardingMode.CREATE,
            proxmox_node=replay_original.proxmox_node,
            proxmox_vm_id=replay_original.proxmox_vm_id,
            pve_selection_marker=_MARKER,
            pool_id=seed.pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        assert replay.id == replay_original.id
        assert not session.in_transaction()
        assert exercise(session, replay) == {"api_transaction_open": False, "row": replay.id}


def test_mysql_confirm_relocks_fresh_authority_after_api_row_lock(
    mysql_factory: sessionmaker[Session],
) -> None:
    seed = _seed(mysql_factory)
    operation = _create_operation(mysql_factory, seed, vm_id=21_003)
    observed: dict[str, Any] = {}

    class ConfirmProbeRpc:
        def confirm(self, operation_id: UUID):
            with mysql_factory() as rpc_session:
                rpc_session.execute(text("SET SESSION innodb_lock_wait_timeout=2"))
                observed["api_transaction_open"] = api_session_holder["session"].in_transaction()
                locked = rpc_session.scalar(
                    select(ResourceOnboardingOperation)
                    .where(ResourceOnboardingOperation.id == operation_id)
                    .with_for_update()
                )
                assert locked is not None
                locked.status = ResourceOnboardingStatus.NEEDS_ATTENTION
                locked.stage = "NEEDS_ATTENTION"
                locked.reason_code = "CONFIRMATION_REQUIRED"
                locked.last_host_sequence = 20
                rpc_session.commit()
            return {
                "operation_id": str(operation_id),
                "status": "QUEUED",
                "stage": "ACCEPTED",
                "reason_code": "NONE",
                "sequence": 1,
                "credentials_received": True,
            }

    api_session_holder: dict[str, Session] = {}
    with mysql_factory() as session:
        api_session_holder["session"] = session
        locked_api = session.scalar(
            select(ResourceOnboardingOperation)
            .where(ResourceOnboardingOperation.id == operation.id)
            .with_for_update()
        )
        assert locked_api is not None
        confirmed = confirm_operation(
            session,
            operation_id=operation.id,
            rpc=ConfirmProbeRpc(),
        )
        assert confirmed.status == ResourceOnboardingStatus.NEEDS_ATTENTION
        assert confirmed.last_host_sequence == 20
        assert confirmed.reason_code == "CONFIRMATION_REQUIRED"
    assert observed == {"api_transaction_open": False}


def test_mysql_default_update_marker_retry_reuses_db_reservation_without_pve_replay(
    mysql_factory: sessionmaker[Session], monkeypatch,
) -> None:
    """Same public UPDATE key reuses the frozen marker and operation row."""

    seed = _seed(mysql_factory)
    create = _create_operation(mysql_factory, seed, vm_id=21_002)
    _set_credentials_received(mysql_factory, create.id)
    source_marker = str(uuid4())
    with mysql_factory() as session:
        registered, fence = begin_maintenance(session, operation_id=create.id)
        import app.workspaces.registration as registration_domain

        monkeypatch.setattr(
            registration_domain,
            "current_source",
            lambda: RegistrationSource(
                state="ACTIVE",
                marker=source_marker,
                declared=(
                    {
                        "provider": "primary",
                        "proxmox_node": create.proxmox_node,
                        "proxmox_vm_id": create.proxmox_vm_id,
                        "connection_id": create.connection_id,
                        "certificate_policy": "STRICT",
                    },
                ),
            ),
        )
        complete_registration(
            session,
            operation_id=create.id,
            generation=fence.generation,
            result={
                "connection_id": create.connection_id,
                "source_version_marker": source_marker,
                "pve_selection_marker": _MARKER,
                "vm_name": "FE013D update retry VM",
            },
        )
        end_maintenance(session, operation_id=create.id, generation=fence.generation)
        instance_id = session.get(ResourceOnboardingOperation, create.id).result_instance_id
        assert instance_id is not None

    marker = selection_marker(
        create.proxmox_node,
        create.proxmox_vm_id,
        "FE013D update retry VM",
        ProxmoxStatus.STOPPED.value,
    )
    operation_key = uuid4()
    with mysql_factory() as session:
        reserved = create_operation(
            session,
            actor_user_id=seed.user_id,
            operation_key=operation_key,
            mode=OnboardingMode.CREDENTIAL_UPDATE,
            proxmox_node=None,
            proxmox_vm_id=None,
            pve_selection_marker=marker,
            pool_id=None,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=instance_id,
            retry_of=None,
        )
        reserved_id = reserved.id
        assert reserved.status == ResourceOnboardingStatus.AWAITING_INPUT

    settings = Settings(
        database_url=SecretStr(str(mysql_factory.kw["bind"].url)),
        resource_onboarding_enabled=True,
        resource_onboarding_socket_path="/run/fe013d/onboarding.sock",
    )

    class NoPveReplay:
        def get_vm_status(self, *_args, **_kwargs):
            raise AssertionError("DB-only marker retry must not read PVE")

    class Rpc:
        enabled = True

        def submit(self, operation_id, _credentials):
            with mysql_factory() as rpc_session:
                rpc_session.execute(text("SET SESSION innodb_lock_wait_timeout=2"))
                assert not api_session_holder["session"].in_transaction()
                assert rpc_session.scalar(
                    select(ResourceOnboardingOperation.id)
                    .where(ResourceOnboardingOperation.id == operation_id)
                    .with_for_update()
                ) == operation_id
            return {
                "accepted": True,
                "operation_id": str(operation_id),
                "status": "QUEUED",
                "stage": "ACCEPTED",
                "reason_code": "NONE",
                "sequence": 0,
                "credentials_received": True,
            }

    api_session_holder: dict[str, Session] = {}

    monkeypatch.setattr(
        "app.api.resource_onboarding.OnboardingRpcClient", lambda _settings: Rpc()
    )
    payload = ResourceOnboardingCreateRequest(
        operation_key=operation_key,
        mode=OnboardingMode.CREDENTIAL_UPDATE,
        instance_id=instance_id,
        credentials=UpdateCredentials(
            password=SecretStr("synthetic-update-password"),
            username_action="KEEP",
            domain_action="KEEP",
        ),
    )
    provider = NoPveReplay()
    with mysql_factory() as session:
        api_session_holder["session"] = session
        admin = session.get(User, seed.user_id)
        first = create_onboarding_operation(
            payload,
            request=SimpleNamespace(),
            response=Response(),
            session=session,
            admin=admin,
            settings=settings,
            provider=provider,
        )
        first_id = first.id
        first_marker = session.get(ResourceOnboardingOperation, first_id).pve_selection_marker
    assert first_id == reserved_id

    monkeypatch.setattr("app.api.resource_onboarding.OnboardingRpcClient", lambda _settings: Rpc())
    with mysql_factory() as session:
        api_session_holder["session"] = session
        replay = create_onboarding_operation(
            payload,
            request=SimpleNamespace(),
            response=Response(),
            session=session,
            admin=session.get(User, seed.user_id),
            settings=settings,
            provider=provider,
        )
        assert replay.id == first_id
        assert session.get(ResourceOnboardingOperation, first_id).pve_selection_marker == first_marker


def test_mysql_same_vm_reservation_has_one_winner(
    mysql_factory: sessionmaker[Session],
) -> None:
    seed = _seed(mysql_factory)
    node = f"fe013d-vm-node-{uuid4().hex[:10]}"
    vm_id = 30_001 + int(uuid4().hex[:6], 16)
    keys = [uuid4(), uuid4()]

    def create_with_key(key: UUID):
        try:
            return (
                "OK",
                _create_operation(
                    mysql_factory,
                    seed,
                    operation_key=key,
                    vm_id=vm_id,
                    node=node,
                ),
            )
        except AppError as exc:
            return (exc.code, None)

    results = _bounded_parallel(
        [lambda: create_with_key(keys[0]), lambda: create_with_key(keys[1])]
    )
    assert sum(result[0] == "OK" for result in results) == 1
    assert sum(result[0] == "TARGET_RESERVATION_CONFLICT" for result in results) == 1


def test_mysql_begin_maintenance_race_and_legacy_activity_fence(
    mysql_factory: sessionmaker[Session], request,
) -> None:
    seed = _seed(mysql_factory)
    first = _create_operation(mysql_factory, seed, vm_id=40_001)
    second = _create_operation(mysql_factory, seed, vm_id=40_002)
    _set_credentials_received(mysql_factory, first.id)
    _set_credentials_received(mysql_factory, second.id)
    request.addfinalizer(lambda: _cleanup_mysql_case(mysql_factory, second.id))
    request.addfinalizer(lambda: _cleanup_mysql_case(mysql_factory, first.id))

    def begin(operation_id: UUID):
        with mysql_factory() as session:
            operation, fence = begin_maintenance(session, operation_id=operation_id)
            return (
                operation.id,
                operation.status.value,
                fence.holder_operation_id,
                fence.phase,
            )

    results = _bounded_parallel([lambda: begin(first.id), lambda: begin(second.id)])
    statuses = {result[1] for result in results}
    assert statuses == {
        ResourceOnboardingStatus.APPLYING.value,
        ResourceOnboardingStatus.WAITING_FOR_IDLE.value,
    }
    holder = next(
        result[2] for result in results if result[1] == ResourceOnboardingStatus.APPLYING.value
    )
    assert holder is not None

    with mysql_factory() as session:
        with pytest.raises(AppError) as blocked:
            assert_new_activity_allowed(session)
        assert blocked.value.code == "WORKSPACE_CONFIGURATION_MAINTENANCE"


def test_mysql_fence_lock_waits_for_real_legacy_activity_commit(
    mysql_factory: sessionmaker[Session],
) -> None:
    """A real MySQL lock waiter is observed before legacy activity commits."""

    seed = _seed(mysql_factory)
    operation = _create_operation(mysql_factory, seed, vm_id=60_001)
    _set_credentials_received(mysql_factory, operation.id)
    activity = _seed_legacy_activity(mysql_factory, seed)
    engine = mysql_factory.kw["bind"]
    legacy_guard_acquired = threading.Event()
    legacy_effects_ready = threading.Event()
    release_legacy = threading.Event()
    legacy_connection_ready = threading.Event()
    maintenance_connection_ready = threading.Event()
    legacy_errors: list[BaseException] = []
    connection_ids: dict[str, int] = {}

    def legacy_writer() -> str:
        try:
            with mysql_factory() as session:
                session.connection().info["fe013d_probe_role"] = "legacy"
                connection_ids["legacy"] = session.scalar(text("SELECT CONNECTION_ID()"))
                legacy_connection_ready.set()
                assert_new_activity_allowed(session)
                legacy_guard_acquired.set()
                _activate_legacy_activity(session, activity)
                legacy_effects_ready.set()
                assert release_legacy.wait(15)
                session.commit()
                return "legacy-committed"
        except BaseException as error:
            legacy_errors.append(error)
            legacy_effects_ready.set()
            raise

    def maintenance_writer() -> str:
        assert legacy_guard_acquired.wait(15)
        session = mysql_factory()
        try:
            session.connection().info["fe013d_probe_role"] = "maintenance"
            connection_ids["maintenance"] = session.scalar(text("SELECT CONNECTION_ID()"))
            maintenance_connection_ready.set()
            operation_result, _fence = begin_maintenance(session, operation_id=operation.id)
            assert operation_result.status == ResourceOnboardingStatus.WAITING_FOR_IDLE
            return operation_result.status.value
        finally:
            session.close()

    def wait_for_mysql_lock_wait() -> dict[str, Any]:
        if not legacy_connection_ready.wait(15):
            future_result(legacy_future, "legacy writer", timeout=20)
            raise AssertionError("legacy connection id was not published")
        if not maintenance_connection_ready.wait(15):
            future_result(maintenance_future, "maintenance writer", timeout=20)
            raise AssertionError("maintenance connection id was not published")
        requesting = connection_ids["maintenance"]
        blocking = connection_ids["legacy"]
        query = text(
            "SELECT req.PROCESSLIST_ID AS requesting_id, "
            "block.PROCESSLIST_ID AS blocking_id "
            "FROM performance_schema.data_lock_waits waits "
            "JOIN performance_schema.threads req "
            "ON req.THREAD_ID=waits.REQUESTING_THREAD_ID "
            "JOIN performance_schema.threads block "
            "ON block.THREAD_ID=waits.BLOCKING_THREAD_ID "
            "WHERE req.PROCESSLIST_ID=:requesting "
            "AND block.PROCESSLIST_ID=:blocking"
        )
        deadline = time.monotonic() + 15
        with engine.connect() as observer:
            while time.monotonic() < deadline:
                rows = observer.execute(
                    query, {"requesting": requesting, "blocking": blocking}
                ).mappings().all()
                if rows:
                    return dict(rows[0])
                if release_legacy.wait(0.1):
                    break
        raise AssertionError(
            "performance_schema.data_lock_waits did not show maintenance waiting "
            f"for legacy (requesting={requesting}, blocking={blocking})"
        )

    executor = ThreadPoolExecutor(max_workers=2)
    legacy_future = executor.submit(legacy_writer)
    maintenance_future = executor.submit(maintenance_writer)
    active_error: BaseException | None = None
    try:
        def future_result(future, label: str, timeout: float = 30):
            try:
                return future.result(timeout=timeout)
            except BaseException as error:
                raise AssertionError(f"{label} failed: {error!r}") from error

        if not legacy_effects_ready.wait(15):
            future_result(legacy_future, "legacy writer", timeout=20)
            future_result(maintenance_future, "maintenance writer", timeout=20)
            raise AssertionError("legacy writer did not publish activity")
        if legacy_errors:
            future_result(maintenance_future, "maintenance writer", timeout=20)
            raise AssertionError(
                f"legacy writer failed before publishing activity: {legacy_errors[0]!r}"
            ) from legacy_errors[0]
        lock_wait = wait_for_mysql_lock_wait()
        assert lock_wait["requesting_id"] == connection_ids["maintenance"]
        assert lock_wait["blocking_id"] == connection_ids["legacy"]
        release_legacy.set()
        assert future_result(legacy_future, "legacy writer") == "legacy-committed"
        assert future_result(maintenance_future, "maintenance writer") == ResourceOnboardingStatus.WAITING_FOR_IDLE.value
        with mysql_factory() as session:
            assert session.scalar(select(WorkspaceLeaseSlot.workspace_instance_id)) == activity["instance_id"]
            assert session.scalar(select(GuacamoleLaunchIntent.id)) is not None
            inspected, fence = inspect_operation(session, operation_id=operation.id)
            assert inspected.status == ResourceOnboardingStatus.WAITING_FOR_IDLE
            assert fence.phase == "IDLE" and fence.holder_operation_id is None
    except BaseException as error:
        active_error = error
        raise
    finally:
        release_legacy.set()
        for future, label in (
            (legacy_future, "legacy writer"),
            (maintenance_future, "maintenance writer"),
        ):
            try:
                future.result(timeout=30)
            except BaseException as error:
                if active_error is None:
                    raise AssertionError(f"{label} failed during cleanup: {error!r}") from error
                active_error.add_note(f"{label} failed during cleanup: {error!r}")
        executor.shutdown(wait=True)
        _cleanup_mysql_case(mysql_factory, operation.id, activity)


def test_mysql_maintenance_held_rejects_legacy_acquire_and_patch_without_new_facts(
    mysql_factory: sessionmaker[Session], request,
) -> None:
    seed = _seed(mysql_factory)
    operation = _create_operation(mysql_factory, seed, vm_id=61_001)
    _set_credentials_received(mysql_factory, operation.id)
    activity = _seed_legacy_activity(mysql_factory, seed)
    request.addfinalizer(
        lambda: _cleanup_mysql_case(mysql_factory, operation.id, activity)
    )

    # The prepared lease graph is inactive, so maintenance can acquire the
    # singleton before the legacy entrypoints are attempted.
    with mysql_factory() as session:
        operation_result, fence = begin_maintenance(session, operation_id=operation.id)
        assert operation_result.status == ResourceOnboardingStatus.APPLYING
        assert fence.holder_operation_id == operation.id
        generation = fence.generation

    with mysql_factory() as session:
        before = {
            "leases": session.scalar(select(WorkspaceLease.id).where(WorkspaceLease.id == activity["lease_id"])),
            "slots": session.scalar(select(WorkspaceLeaseSlot.workspace_instance_id)),
            "intents": session.scalar(select(GuacamoleLaunchIntent.id)),
        }
        with pytest.raises(AppError) as acquire_error:
            acquire_lease(
                session,
                environment_id=activity["environment_id"],
                user_id=seed.user_id,
                duration_minutes=30,
                reason="maintenance rejection probe",
                idempotency_key=f"maintenance-acquire-{uuid4()}",
            )
        assert acquire_error.value.code == "WORKSPACE_CONFIGURATION_MAINTENANCE"
        after = {
            "slots": session.scalar(select(WorkspaceLeaseSlot.workspace_instance_id)),
            "intents": session.scalar(select(GuacamoleLaunchIntent.id)),
        }
        assert after == {"slots": before["slots"], "intents": before["intents"]}

    from types import SimpleNamespace
    from app.api.workspaces import WorkspaceInstancePatch, update_workspace_instance

    with mysql_factory() as session:
        instance = session.get(WorkspaceInstance, activity["instance_id"])
        assert instance is not None
        with pytest.raises(AppError) as patch_error:
            update_workspace_instance(
                WorkspaceInstancePatch(vm_name="must-not-change"),
                instance_id=instance.id,
                request=SimpleNamespace(client=SimpleNamespace(host="testclient")),
                session=session,
                admin=session.get(User, seed.user_id),
            )
        assert patch_error.value.code == "WORKSPACE_CONFIGURATION_MAINTENANCE"
        session.rollback()
        assert session.get(WorkspaceInstance, instance.id).vm_name != "must-not-change"

    # Restore the prepared graph before checking that no legacy fact changed.
    with mysql_factory() as session:
        lease = session.get(WorkspaceLease, activity["lease_id"])
        instance = session.get(WorkspaceInstance, activity["instance_id"])
        assert lease is not None and instance is not None
        session.query(WorkspaceLeaseSlot).filter_by(workspace_instance_id=instance.id).delete()
        session.query(GuacamoleLaunchIntent).filter_by(lease_id=lease.id).delete()
        lease.status = WorkspaceLeaseStatus.RELEASED
        lease.released_at = utcnow()
        instance.status = WorkspaceInstanceStatus.AVAILABLE
        session.commit()
        inspected, held = inspect_operation(session, operation_id=operation.id)
        assert inspected.status == ResourceOnboardingStatus.APPLYING
        assert held.generation == generation


def test_mysql_raw_registration_reads_pve_before_fence_and_one_commits(
    mysql_factory: sessionmaker[Session], monkeypatch,
) -> None:
    """Both raw requests finish external validation before one DB winner commits."""

    seed = _seed(mysql_factory)
    node = f"fe013d-raw-race-{uuid4().hex[:10]}"
    vm_id = 62_001 + int(uuid4().hex[:5], 16)
    connection_id = f"raw-race-cid-{uuid4().hex[:10]}"
    source_marker = str(uuid4())
    vm_name = "FE013D raw race VM"
    marker = selection_marker(node, vm_id, vm_name, ProxmoxStatus.STOPPED.value)
    source = RegistrationSource(
        state="ACTIVE",
        marker=source_marker,
        declared=(
            {
                "provider": "primary",
                "proxmox_node": node,
                "proxmox_vm_id": vm_id,
                "connection_id": connection_id,
                "certificate_policy": "STRICT",
            },
        ),
    )
    monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
    discovery_gate = threading.Barrier(2, timeout=15)

    class BarrierProvider:
        def discover_vms(self):
            discovery_gate.wait()
            return (
                ProxmoxVmSnapshot(
                    node=node,
                    vm_id=vm_id,
                    name=vm_name,
                    status=ProxmoxStatus.STOPPED,
                    uptime_seconds=None,
                    cpu_usage=None,
                    memory_used_bytes=None,
                    memory_max_bytes=None,
                    collected_at=utcnow(),
                ),
            )

    payload = WorkspaceInstanceCreate(
        pool_id=seed.pool_id,
        proxmox_node=node,
        proxmox_vm_id=vm_id,
        compatibility_key="synthetic-compatibility",
        guacamole_connection_id=connection_id,
        pve_selection_marker=marker,
        rdp_source_version_marker=source_marker,
    )

    def invoke():
        with mysql_factory() as session:
            admin = session.get(User, seed.user_id)
            assert admin is not None
            try:
                instance = create_workspace_instance(
                    payload,
                    request=SimpleNamespace(client=SimpleNamespace(host="testclient")),
                    session=session,
                    admin=admin,
                    provider=BarrierProvider(),
                )
                return "OK", instance.id
            except AppError as exc:
                session.rollback()
                return exc.code, None

    results = _bounded_parallel([invoke, invoke])
    assert sum(item[0] == "OK" for item in results) == 1
    assert sum(item[0] == "WORKSPACE_INSTANCE_CONFLICT" for item in results) == 1
    with mysql_factory() as session:
        instances = session.scalars(
            select(WorkspaceInstance).where(
                WorkspaceInstance.proxmox_node == node,
                WorkspaceInstance.proxmox_vm_id == vm_id,
            )
        ).all()
        assert len(instances) == 1
        assert (
            session.scalar(
                select(AuditLog.id).where(
                    AuditLog.object_type == "WORKSPACE_INSTANCE",
                    AuditLog.object_id == instances[0].id,
                    AuditLog.action == "WORKSPACE_INSTANCE_CREATED",
                )
            )
            is not None
        )


def test_mysql_prevalidated_registration_unique_flush_rolls_back_loser(
    mysql_factory: sessionmaker[Session],
) -> None:
    """A real second flush maps the target unique race without an audit orphan."""

    seed = _seed(mysql_factory)
    node = f"fe013d-flush-race-{uuid4().hex[:10]}"
    vm_id = 63_001 + int(uuid4().hex[:5], 16)
    connection_id = f"flush-race-cid-{uuid4().hex[:10]}"
    source_marker = str(uuid4())
    external_gate = threading.Barrier(2, timeout=15)
    first_committed = threading.Event()

    def insert_prevalidated(first: bool):
        # Both callers have completed the same read-only source/PVE checks;
        # this gate is the boundary before the final registration transaction.
        external_gate.wait()
        with mysql_factory() as session:
            try:
                if not first:
                    assert first_committed.wait(15)
                register_workspace_instance_in_transaction(
                    session,
                    actor_user_id=seed.user_id,
                    proxmox_node=node,
                    proxmox_vm_id=vm_id,
                    vm_name="FE013D flush race VM",
                    pool_id=seed.pool_id,
                    dedicated_environment_id=None,
                    compatibility_key="synthetic-compatibility",
                    vm_ip=None,
                    connection_id=connection_id,
                    registration_source_marker=source_marker,
                    audit_action="WORKSPACE_INSTANCE_CREATED",
                )
                session.commit()
                if first:
                    first_committed.set()
                return "OK"
            except IntegrityError:
                session.rollback()
                return "WORKSPACE_INSTANCE_CONFLICT"

    results = _bounded_parallel(
        [lambda: insert_prevalidated(True), lambda: insert_prevalidated(False)]
    )
    assert results == ["OK", "WORKSPACE_INSTANCE_CONFLICT"] or results == [
        "WORKSPACE_INSTANCE_CONFLICT",
        "OK",
    ]
    with mysql_factory() as session:
        instances = session.scalars(
            select(WorkspaceInstance).where(
                WorkspaceInstance.proxmox_node == node,
                WorkspaceInstance.proxmox_vm_id == vm_id,
            )
        ).all()
        assert len(instances) == 1
        assert (
            session.scalar(
                select(AuditLog.id).where(
                    AuditLog.object_type == "WORKSPACE_INSTANCE",
                    AuditLog.object_id == instances[0].id,
                    AuditLog.action == "WORKSPACE_INSTANCE_CREATED",
                )
            )
            is not None
        )


def test_mysql_idle_reservation_blocks_raw_registration_and_patch(
    mysql_factory: sessionmaker[Session], monkeypatch,
) -> None:
    seed = _seed(mysql_factory)
    node = f"fe013d-idle-reserved-{uuid4().hex[:10]}"
    vm_id = 64_001 + int(uuid4().hex[:5], 16)
    connection_id = f"idle-reserved-cid-{uuid4().hex[:10]}"
    source_marker = str(uuid4())
    vm_name = "FE013D idle reservation VM"
    marker = selection_marker(node, vm_id, vm_name, ProxmoxStatus.STOPPED.value)
    declaration = {
        "provider": "primary",
        "proxmox_node": node,
        "proxmox_vm_id": vm_id,
        "connection_id": connection_id,
        "certificate_policy": "STRICT",
    }
    source = RegistrationSource(
        state="ACTIVE", marker=source_marker, declared=(declaration,)
    )
    monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)

    class Provider:
        def discover_vms(self):
            return (
                ProxmoxVmSnapshot(
                    node=node,
                    vm_id=vm_id,
                    name=vm_name,
                    status=ProxmoxStatus.STOPPED,
                    uptime_seconds=None,
                    cpu_usage=None,
                    memory_used_bytes=None,
                    memory_max_bytes=None,
                    collected_at=utcnow(),
                ),
            )

    operation = _create_operation(mysql_factory, seed, node=node, vm_id=vm_id)
    # CREATE reserves a server-owned CID.  Align the approved declaration with
    # that exact identity to prove the idle-fence reservation check runs after
    # external validation but before any row is inserted.
    declaration["connection_id"] = operation.connection_id
    payload = WorkspaceInstanceCreate(
        pool_id=seed.pool_id,
        proxmox_node=node,
        proxmox_vm_id=vm_id,
        compatibility_key="synthetic-compatibility",
        guacamole_connection_id=operation.connection_id,
        pve_selection_marker=marker,
        rdp_source_version_marker=source_marker,
    )
    with mysql_factory() as session:
        with pytest.raises(AppError) as raw_blocked:
            create_workspace_instance(
                payload,
                request=SimpleNamespace(client=SimpleNamespace(host="testclient")),
                session=session,
                admin=session.get(User, seed.user_id),
                provider=Provider(),
            )
        assert raw_blocked.value.code == "RESOURCE_ONBOARDING_IN_PROGRESS"
        session.rollback()
        assert session.scalar(
            select(WorkspaceInstance.id).where(
                WorkspaceInstance.proxmox_node == node,
                WorkspaceInstance.proxmox_vm_id == vm_id,
            )
        ) is None

    patch_node = f"fe013d-idle-patch-{uuid4().hex[:10]}"
    patch_vm_id = vm_id + 1
    patch_instance_id = uuid4()
    with mysql_factory() as session:
        instance = WorkspaceInstance(
            id=patch_instance_id,
            pool_id=seed.pool_id,
            proxmox_node=patch_node,
            proxmox_vm_id=patch_vm_id,
            vm_name="FE013D patch target",
            compatibility_key="synthetic-compatibility",
            guacamole_connection_id=f"patch-cid-{uuid4().hex[:10]}",
            status=WorkspaceInstanceStatus.MAINTENANCE,
        )
        session.add(instance)
        session.flush()
        session.add(
            ResourceOnboardingOperation(
                actor_user_id=seed.user_id,
                operation_key=str(uuid4()),
                mode="CREATE",
                proxmox_node=patch_node,
                proxmox_vm_id=patch_vm_id,
                pve_selection_marker=_MARKER,
                source_version_marker=source_marker,
                pool_id=seed.pool_id,
                dedicated_environment_id=None,
                compatibility_key="synthetic-compatibility",
                instance_id=None,
                active_reservation=True,
                connection_id=instance.guacamole_connection_id,
                metadata_fingerprint="b" * 64,
                status="AWAITING_INPUT",
                stage="AWAITING_INPUT",
                reason_code="INPUT_REQUIRED",
            )
        )
        session.commit()

    from app.api.workspaces import WorkspaceInstancePatch, update_workspace_instance

    with mysql_factory() as session:
        admin = session.get(User, seed.user_id)
        with pytest.raises(AppError) as patch_blocked:
            update_workspace_instance(
                WorkspaceInstancePatch(vm_name="must-not-change"),
                instance_id=patch_instance_id,
                request=SimpleNamespace(client=SimpleNamespace(host="testclient")),
                session=session,
                admin=admin,
            )
        assert patch_blocked.value.code == "RESOURCE_ONBOARDING_IN_PROGRESS"
        session.rollback()
        target = session.get(WorkspaceInstance, patch_instance_id)
        assert target is not None and target.vm_name == "FE013D patch target"


def test_mysql_registration_result_audit_and_completion_are_atomic_and_reinspectable(
    mysql_factory: sessionmaker[Session], monkeypatch,
) -> None:
    seed = _seed(mysql_factory)
    operation = _create_operation(mysql_factory, seed, vm_id=50_001)
    _set_credentials_received(mysql_factory, operation.id)

    with mysql_factory() as session:
        registered, fence = begin_maintenance(session, operation_id=operation.id)
        generation = fence.generation
        assert registered.status == ResourceOnboardingStatus.APPLYING
        import app.workspaces.registration as registration_domain

        monkeypatch.setattr(
            registration_domain,
            "current_source",
            lambda: RegistrationSource(
                state="ACTIVE",
                marker=_SOURCE25_MARKER,
                declared=(
                    {
                        "provider": "primary",
                        "proxmox_node": operation.proxmox_node,
                        "proxmox_vm_id": operation.proxmox_vm_id,
                        "connection_id": operation.connection_id,
                        "certificate_policy": "STRICT",
                    },
                ),
            ),
        )
        complete_registration(
            session,
            operation_id=operation.id,
            generation=generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": _SOURCE25_MARKER,
                "vm_name": "FE013D synthetic VM",
            },
        )

    with mysql_factory() as session:
        inspected, fence = inspect_operation(session, operation_id=operation.id)
        assert inspected.status == ResourceOnboardingStatus.REGISTERING
        assert inspected.stage.value == "REGISTERED"
        assert inspected.result_instance_id is not None
        assert inspected.active_reservation is True
        assert fence.phase == "REGISTERING"
        instance = session.get(WorkspaceInstance, inspected.result_instance_id)
        assert instance is not None
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == instance.id,
                AuditLog.action == "WORKSPACE_INSTANCE_CREATED",
            )
        )
        assert audit is not None
        assert (
            session.scalar(
                select(ResourceOnboardingOperation).where(
                    ResourceOnboardingOperation.result_instance_id == instance.id
                )
            )
            is not None
        )

        end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )

    with mysql_factory() as session:
        inspected, fence = inspect_operation(session, operation_id=operation.id)
        assert inspected.status == ResourceOnboardingStatus.COMPLETED
        assert inspected.result_instance_id is not None
        assert inspected.active_reservation is None
        assert fence.phase == "IDLE"
        assert fence.holder_operation_id is None
        assert (
            session.scalar(
                select(WorkspaceInstance.id).where(
                    WorkspaceInstance.id == inspected.result_instance_id
                )
            )
            == inspected.result_instance_id
        )


def test_mysql_operation_table_has_no_credential_columns(
    mysql_factory: sessionmaker[Session],
) -> None:
    with mysql_factory() as session:
        columns = {
            column["name"]
            for column in inspect(session.bind).get_columns("resource_onboarding_operations")
        }
    assert columns.isdisjoint({"hostname", "port", "username", "domain", "password"})


def test_mysql_missing_global_fence_fails_closed_without_recreating_row(
    mysql_factory: sessionmaker[Session],
) -> None:
    with mysql_factory() as session:
        session.query(GuacamoleMaintenanceFence).filter_by(scope="GLOBAL").delete()
        session.commit()

    with mysql_factory() as session:
        with pytest.raises(AppError) as blocked:
            assert_new_activity_allowed(session)
        assert blocked.value.code == "HOST_UNAVAILABLE"
        session.rollback()
        assert session.scalar(
            select(GuacamoleMaintenanceFence.scope).where(
                GuacamoleMaintenanceFence.scope == "GLOBAL"
            )
        ) is None

    with mysql_factory() as session:
        session.add(
            GuacamoleMaintenanceFence(
                scope="GLOBAL",
                generation=0,
                phase="IDLE",
            )
        )
        session.commit()
