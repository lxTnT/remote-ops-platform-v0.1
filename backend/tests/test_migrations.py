from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Column, MetaData, Table, create_engine, event, inspect, select, text
from sqlalchemy.dialects import mysql, sqlite
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateColumn

from alembic import command
from app.auth_schema import require_ldap_schema
from app.core.config import get_settings
from app.db import models
from app.db.models import WorkspaceLeaseReleaseRetry


class _MigrationFKWitness:
    """Observe Alembic's own sessions without executing through SQLAlchemy again."""

    def __init__(self):
        self.engine_count = 0
        self.connection_ids = set()
        self.probes = {"before": 0, "after": 0}
        self.ddl = {"before": 0, "after": 0}

    def _probe(self, connection, statement, phase):
        cursor = None
        failure = None
        try:
            cursor = connection.connection.dbapi_connection.cursor()
            cursor.execute("SELECT CONNECTION_ID(), @@FOREIGN_KEY_CHECKS")
            row = cursor.fetchone()
        except Exception:
            # Do not propagate driver messages containing connection/configuration data.
            failure = RuntimeError("migration FK probe query failed")
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    if failure is None:
                        failure = RuntimeError("migration FK probe cursor close failed")
        if failure is not None:
            raise failure from None
        if (
            not isinstance(row, (tuple, list))
            or len(row) != 2
            or type(row[0]) is not int
            or row[0] <= 0
            or type(row[1]) is not int
            or row[1] not in (0, 1)
        ):
            raise RuntimeError("migration FK probe malformed result")
        if row[1] != 1:
            raise RuntimeError("migration connection foreign keys disabled")
        self.connection_ids.add(row[0])
        self.probes[phase] += 1
        tokens = statement.lstrip().split(None, 1)
        if tokens and tokens[0].upper() in {"CREATE", "ALTER", "DROP", "RENAME", "TRUNCATE"}:
            self.ddl[phase] += 1

    def before(self, connection, cursor, statement, parameters, context, executemany):
        self._probe(connection, statement, "before")

    def after(self, connection, cursor, statement, parameters, context, executemany):
        self._probe(connection, statement, "after")

    def summary(self):
        assert self.engine_count > 0 and self.connection_ids, "no actual migration connection"
        assert self.ddl["before"] > 0 and self.ddl["after"] > 0, "no actual migration DDL"
        return {
            "engine_count": self.engine_count,
            "connection_ids": sorted(self.connection_ids),
            "before": self.probes["before"],
            "after": self.probes["after"],
            "ddl_before": self.ddl["before"],
            "ddl_after": self.ddl["after"],
        }


@contextmanager
def _migration_fk_witness(monkeypatch):
    """env.py imports this factory afresh; preserve the actual NullPool engine."""
    original_factory = sqlalchemy.engine_from_config
    witness = _MigrationFKWitness()

    def remove_owned_listener(engine, name, callback):
        if event.contains(engine, name, callback):
            event.remove(engine, name, callback)

    with monkeypatch.context() as patch, ExitStack() as listeners:

        def factory(*args, **kwargs):
            engine = original_factory(*args, **kwargs)
            witness.engine_count += 1
            for name, callback in (
                ("before_cursor_execute", witness.before),
                ("after_cursor_execute", witness.after),
            ):
                # Register cleanup first: even a listen() failure after registration
                # must not leak the partially installed instance listener.
                listeners.callback(remove_owned_listener, engine, name, callback)
                event.listen(engine, name, callback)
            return engine

        patch.setattr(sqlalchemy, "engine_from_config", factory)
        yield witness


class _FakeFKCursor:
    def __init__(self, row):
        self.row = row
        self.closed = False
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        if isinstance(self.row, Exception):
            raise self.row

    def fetchone(self):
        return self.row

    def close(self):
        self.closed = True


class _FakeFKConnection:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.cursors = []
        self.connection = SimpleNamespace(dbapi_connection=self)

    def cursor(self):
        cursor = _FakeFKCursor(next(self.rows))
        self.cursors.append(cursor)
        return cursor

    def connect(self):
        pytest.fail("probe must not open a new connection")

    def execute(self, *args, **kwargs):
        pytest.fail("probe must not recurse through SQLAlchemy execute")


def test_migration_fk_probe_rejects_actual_connection_despite_test_connection_fk1():
    test_connection = _FakeFKConnection([(11, 1)])
    migration_connection = _FakeFKConnection([(22, 0)])
    witness = _MigrationFKWitness()
    with pytest.raises(RuntimeError, match="foreign keys disabled"):
        witness.before(migration_connection, object(), "CREATE TABLE synthetic", (), None, False)
    assert test_connection.cursors == []
    assert migration_connection.cursors[0].closed


def test_migration_fk_probe_preserves_original_cursor_and_attributes_actual_connection():
    connection = _FakeFKConnection([(22, 1), (22, 1)])
    original_cursor = SimpleNamespace(result=object())
    original_result = original_cursor.result
    witness = _MigrationFKWitness()
    for callback in (witness.before, witness.after):
        callback(connection, original_cursor, "\n CREATE TABLE synthetic", (), None, False)
    assert witness.connection_ids == {22}
    assert witness.probes == {"before": 1, "after": 1}
    assert witness.ddl == {"before": 1, "after": 1}
    assert original_cursor.result is original_result
    assert len(connection.cursors) == 2
    assert all(cursor.closed for cursor in connection.cursors)
    assert all(
        cursor.statements == ["SELECT CONNECTION_ID(), @@FOREIGN_KEY_CHECKS"]
        for cursor in connection.cursors
    )


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        ((22, 0), "foreign keys disabled"),
        (RuntimeError("synthetic query error"), "query failed"),
        (None, "malformed"),
        ((22,), "malformed"),
        ((22, 1, 1), "malformed"),
        (("22", 1), "malformed"),
        ((0, 1), "malformed"),
        ((22, "1"), "malformed"),
        ((22, True), "malformed"),
    ],
)
def test_migration_fk_probe_after_failure_closes_probe_cursor(row, reason):
    connection = _FakeFKConnection([(22, 1), row])
    witness = _MigrationFKWitness()
    witness.before(connection, object(), "ALTER TABLE synthetic", (), None, False)
    with pytest.raises(RuntimeError, match=reason):
        witness.after(connection, object(), "ALTER TABLE synthetic", (), None, False)
    assert all(cursor.closed for cursor in connection.cursors)
    assert witness.probes == {"before": 1, "after": 0}
    assert witness.ddl == {"before": 1, "after": 0}


@pytest.mark.parametrize("failure", [None, "body", "factory", "before_register", "after_register"])
def test_migration_fk_factory_scopes_listeners_and_restores_on_failure(monkeypatch, failure):
    engines = [object(), object()]
    calls = []
    listeners = {}
    removed = []
    registration_count = 0
    fault = RuntimeError("synthetic factory/listener/body failure")

    def factory(*args, **kwargs):
        calls.append((args, kwargs))
        if failure == "factory":
            raise fault
        return engines[len(calls) - 1]

    def listen(engine, name, callback):
        nonlocal registration_count
        registration_count += 1
        # Fail during the second engine, including after partial registration.
        if registration_count == 4 and failure == "before_register":
            raise fault
        listeners[engine, name] = callback
        if registration_count == 4 and failure == "after_register":
            raise fault

    def remove(engine, name, callback):
        assert listeners.pop((engine, name)) == callback
        removed.append((engine, name))

    monkeypatch.setattr(sqlalchemy, "engine_from_config", factory)
    monkeypatch.setattr(event, "listen", listen)
    monkeypatch.setattr(event, "remove", remove)
    monkeypatch.setattr(event, "contains", lambda e, n, c: listeners.get((e, n)) == c)
    options = {"synthetic": object()}

    def exercise():
        with _migration_fk_witness(monkeypatch) as witness:
            for engine in engines:
                assert sqlalchemy.engine_from_config(options, prefix="sqlalchemy.") is engine
                connection = _FakeFKConnection([(22, 1), (22, 1)])
                for name in ("before_cursor_execute", "after_cursor_execute"):
                    listeners[engine, name](
                        connection, object(), "DROP TABLE synthetic", (), None, False
                    )
            assert witness.summary() == {
                "engine_count": 2,
                "connection_ids": [22],
                "before": 2,
                "after": 2,
                "ddl_before": 2,
                "ddl_after": 2,
            }
            if failure == "body":
                raise fault

    if failure:
        with pytest.raises(RuntimeError) as caught:
            exercise()
        assert caught.value is fault
    else:
        exercise()
    assert sqlalchemy.engine_from_config is factory
    assert not listeners
    assert (
        len(removed)
        == {None: 4, "body": 4, "factory": 0, "before_register": 3, "after_register": 4}[failure]
    )
    assert all(args[0] is options and kwargs == {"prefix": "sqlalchemy."} for args, kwargs in calls)


def test_migration_fk_witness_rejects_empty_or_no_ddl_success():
    witness = _MigrationFKWitness()
    with pytest.raises(AssertionError, match="migration"):
        witness.summary()
    witness.engine_count = 1
    connection = _FakeFKConnection([(22, 1), (22, 1)])
    for callback in (witness.before, witness.after):
        callback(connection, object(), "SELECT 1", (), None, False)
    with pytest.raises(AssertionError, match="DDL"):
        witness.summary()


def _alembic_config(database_url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _rollback_proof(tmp_path: Path, revision: str) -> Path:
    proof = tmp_path / f"fe01221-backup-{revision}.proof"
    proof.write_text(
        f"FE012_21_BACKUP_PROOF_V1\nhead={revision}\nbackup_id=local-synthetic\n",
        encoding="utf-8",
    )
    return proof


def _load_fe01221_event_contract_migration():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "20260913_0023_fe01221_event_contract.py"
    )
    spec = importlib.util.spec_from_file_location(
        "fe01221_event_contract_migration", migration_path
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


# DEF-008: 0017+ preserve durable evidence; only the pre-0017 interval is
# fully reversible. Keep these expectations independent of migration internals.
_LEGACY_REVISION = "20260814_0016"
_TRANSFER_REVISION = "20260901_0021"
_REFRESH_REVISION = "20260912_0022"
_EVENT_CONTRACT_REVISION = "20260913_0023"
_LDAP_REVISION = "20261029_0027"
_COLLABORATION_REVISION = "20261121_0028"
_ASSET_LIST_REVISION = "20261124_0029"
_ACCESS_GROUP_REVISION = "20261125_0030"
_DOMAIN_SELF_SERVICE_REVISION = "20261126_0031"
_BACKEND_SETTINGS = "20261126_0032"
_BACKEND_HEAD = "20261226_0041"
_REFRESH_COLUMNS = {
    "observation_generation",
    "observation_applied_generation",
    "observation_settled_generation",
    "observation_binding_revision",
    "observation_started_at",
    "observation_received_at",
    "observation_deadline_at",
    "observation_binding_hash",
    "observation_result",
    "proxmox_refresh_claim_hash",
    "proxmox_refresh_claim_until",
    "proxmox_refresh_next_attempt_at",
    "proxmox_refresh_failure_count",
}
_REFRESH_INDEXES = {
    "ix_workspace_instances_refresh_scan",
    "ix_workspace_instances_refresh_due",
}
_RETAINED_TABLES = (
    "users",
    "hospitals",
    "remote_environments",
    "workspace_instances",
    "workspace_leases",
    "file_transfer_records",
    "file_transfer_outbox",
    "audit_logs",
    "workspace_lease_release_retries",
)

_EVENT_SESSION_COLUMNS = {
    "connect_event_id",
    "disconnect_event_id",
    "connection_id",
    "launch_reference",
    "ticket_digest",
    "browser_session_digest",
    "release_generation",
    "release_binding_fingerprint",
}
_EVENT_RECEIPT_COLUMNS = {
    "event_id",
    "event_type",
    "lease_id",
    "connection_id",
    "launch_reference",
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
}
_EVENT_RECEIPT_SEMANTIC_COLUMNS = (
    "event_type",
    "lease_id",
    "launch_reference",
    "guacamole_session_id",
)


def _assert_migration_integrity(engine: Engine) -> None:
    with engine.connect() as connection:
        if engine.dialect.name == "mysql":
            assert connection.scalar(text("SELECT @@FOREIGN_KEY_CHECKS")) == 1
        else:
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    # PRAGMA alone cannot expose dangling FK definitions in an empty table.
    for name in tables:
        for foreign_key in inspector.get_foreign_keys(name):
            assert foreign_key["referred_table"] in tables
    if "file_transfer_records" in tables:
        edges = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]))
            for fk in inspector.get_foreign_keys("file_transfer_records")
        }
        assert (("lease_id",), "workspace_leases", ("id",)) in edges
        assert (("operator_id",), "users", ("id",)) in edges
        outbox_edges = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]))
            for fk in inspector.get_foreign_keys("file_transfer_outbox")
        }
        assert (("transfer_id",), "file_transfer_records", ("id",)) in outbox_edges
    if "workspace_lease_release_retries" in tables:
        assert inspector.get_foreign_keys("workspace_lease_release_retries") == []


def _assert_migration_revision(engine: Engine, revision: str | None) -> None:
    with engine.connect() as connection:
        assert connection.scalars(text("SELECT version_num FROM alembic_version")).all() == (
            [] if revision is None else [revision]
        )
    _assert_migration_integrity(engine)


def _exercise_legacy_interval(engine: Engine, config: Config) -> None:
    """M1: preserve the historical MySQL FK/index drop-order regression."""
    assert set(inspect(engine).get_table_names()) <= {"alembic_version"}, "empty schema required"
    if inspect(engine).has_table("alembic_version"):
        _assert_migration_revision(engine, None)
    _assert_migration_integrity(engine)
    command.upgrade(config, _LEGACY_REVISION)
    _assert_migration_revision(engine, _LEGACY_REVISION)
    command.downgrade(config, "base")
    _assert_migration_revision(engine, None)
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    command.upgrade(config, _LEGACY_REVISION)
    _assert_migration_revision(engine, _LEGACY_REVISION)


def _assert_refresh_schema(engine: Engine, *, present: bool) -> None:
    inspector = inspect(engine)
    columns = {item["name"] for item in inspector.get_columns("workspace_instances")}
    indexes = {item["name"] for item in inspector.get_indexes("workspace_instances")}
    assert inspector.has_table("proxmox_refresh_control") is present
    if not present:
        assert _REFRESH_COLUMNS.isdisjoint(columns)
        assert _REFRESH_INDEXES.isdisjoint(indexes)
        return
    assert columns >= _REFRESH_COLUMNS
    assert indexes >= _REFRESH_INDEXES
    with engine.connect() as connection:
        control = connection.execute(text("SELECT * FROM proxmox_refresh_control")).mappings().one()
        assert control["id"] == 1 and not control["enabled"]
        assert control["consecutive_failures"] == 0 and not control["time_block"]
        for key in (
            "owner_hash",
            "claim_until",
            "pending_instance_id",
            "pending_generation",
            "pending_owner_hash",
            "pending_binding_revision",
            "pending_binding_hash",
            "pending_deadline",
        ):
            assert control[key] is None
        assert (
            connection.scalar(
                text(
                    "SELECT COUNT(*) FROM workspace_instances WHERE "
                    "proxmox_refresh_claim_hash IS NOT NULL "
                    "OR proxmox_refresh_claim_until IS NOT NULL "
                    "OR observation_deadline_at IS NOT NULL"
                )
            )
            == 0
        )


def _seed_terminal_migration_evidence(engine: Engine) -> None:
    """Self-contained legal graph; never import an environment-gated test module."""
    suffix = uuid.uuid4().hex
    started = models.utcnow() - timedelta(hours=2)
    finished = started + timedelta(minutes=1)
    with Session(engine) as session:
        user = models.User(
            id=uuid.uuid4(),
            name=f"synthetic-l03-{suffix}",
            role=models.UserRole.OPERATOR,
            status=models.UserStatus.ACTIVE,
        )
        hospital = models.Hospital(
            id=uuid.uuid4(),
            external_hospital_id=f"l03-hospital-{suffix}",
            feishu_record_id=f"l03-record-{suffix}",
            name=f"synthetic-l03-{suffix}",
            source_status="ACTIVE",
        )
        environment = models.RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital.id,
            name=f"synthetic-l03-{suffix}",
            environment_type=models.EnvironmentType.TEST,
            workspace_policy=models.WorkspacePolicy.DEDICATED,
            status=models.RemoteEnvironmentStatus.ENABLED,
            file_upload_enabled=True,
            file_download_enabled=True,
        )
        instance = models.WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="synthetic-l03-node",
            proxmox_vm_id=45001,
            vm_name=f"synthetic-l03-{suffix}",
            status=models.WorkspaceInstanceStatus.AVAILABLE,
        )
        lease = models.WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=user.id,
            status=models.WorkspaceLeaseStatus.RELEASED,
            started_at=started,
            expected_end_at=started + timedelta(hours=1),
            released_at=finished,
            release_reason="synthetic migration terminal evidence",
            release_generation=9,
            release_retry_key_hash="a" * 64,
            release_binding_fingerprint="b" * 64,
            file_upload_enabled=True,
            file_download_enabled=True,
            transfer_directory_name="syntheticl03retainedopaque00000001",
        )
        transfer = models.FileTransferRecord(
            id=uuid.uuid4(),
            transfer_id=f"synthetic-l03-{suffix}",
            lease_id=lease.id,
            operator_id=user.id,
            direction=models.TransferDirection.UPLOAD,
            status=models.TransferStatus.COMPLETED,
            extension="txt",
            file_name_digest="c" * 64,
            byte_count=17,
            reason_code="TRANSFER_COMPLETED",
            started_at=started,
            finished_at=finished,
        )
        outbox = models.FileTransferOutbox(
            id=uuid.uuid4(),
            transfer_id=transfer.id,
            event_kind="COMPLETED",
            status="DELIVERED",
            payload={"event_kind": "COMPLETED", "transfer_id": transfer.transfer_id},
            attempts=1,
            next_attempt_at=finished,
            delivered_at=finished,
        )
        audit = models.AuditLog(
            id=uuid.uuid4(),
            actor_user_id=user.id,
            action="FILE_TRANSFER_COMPLETED",
            object_type="FILE_TRANSFER",
            object_id=transfer.id,
            result="SUCCESS",
            change_summary={"event_kind": "COMPLETED", "transfer_id": transfer.transfer_id},
            occurred_at=finished,
        )
        retry = models.WorkspaceLeaseReleaseRetry(
            id=uuid.uuid4(),
            lease_id=lease.id,
            idempotency_key_hash="a" * 64,
            release_generation=9,
            rearmed_count=0,
        )
        # This fixture intentionally seeds the historical 0022 schema.  The
        # current ORM contains additive 0025/0026 columns, so insert only the
        # columns physically present in the selected historical revision.
        # That preserves the old-binary migration proof without backfilling a
        # future registration marker into source-25/24 schemas.
        for row in (user, hospital, environment, instance, lease, transfer, outbox, audit, retry):
            table = Table(row.__tablename__, MetaData(), autoload_with=engine)
            values = {}
            for column in table.c:
                if column.name not in row.__dict__ or row.__dict__[column.name] is None:
                    continue
                value = row.__dict__[column.name]
                if isinstance(value, uuid.UUID):
                    value = value.bytes
                else:
                    value = getattr(value, "value", value)
                values[column.name] = value
            session.execute(table.insert().values(values))
        setting = session.get(models.FileTransferSetting, "global")
        assert setting is not None
        setting.kill_switch_enabled = False
        setting.state_version = 17
        session.commit()
    _assert_migration_integrity(engine)


def _migration_evidence_snapshot(engine: Engine) -> dict[str, list[dict]]:
    """Reflect the actual intermediate schema; never query it with the head ORM."""
    snapshot = {}
    for name in _RETAINED_TABLES:
        table = Table(name, MetaData(), autoload_with=engine)
        excluded = {"file_upload_enabled", "file_download_enabled"}
        if name == "workspace_instances":
            excluded |= _REFRESH_COLUMNS
        with engine.connect() as connection:
            rows = connection.execute(select(*(c for c in table.c if c.name not in excluded)))
            snapshot[name] = [dict(row) for row in rows.mappings()]
        # These tests require an empty schema and insert exactly one complete graph.
        assert len(snapshot[name]) == 1, name
    return snapshot


def _assert_transfer_admission(engine: Engine, *, enabled: bool) -> None:
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT kill_switch_enabled, state_version FROM file_transfer_settings")
        ).all() == [(not enabled, 17)]
        for table in ("remote_environments", "workspace_leases"):
            assert connection.execute(
                text(f"SELECT file_upload_enabled, file_download_enabled FROM {table}")
            ).all() == [(enabled, enabled)]


def _assert_fe01221_schema(engine: Engine, *, present: bool) -> None:
    inspector = inspect(engine)
    session_columns = {item["name"] for item in inspector.get_columns("remote_sessions")}
    if not present:
        assert _EVENT_SESSION_COLUMNS.isdisjoint(session_columns)
        assert not inspector.has_table("guacamole_event_receipts")
        return

    assert session_columns >= _EVENT_SESSION_COLUMNS
    assert inspector.has_table("guacamole_event_receipts")
    receipt_columns = {item["name"] for item in inspector.get_columns("guacamole_event_receipts")}
    assert receipt_columns >= _EVENT_RECEIPT_COLUMNS

    session_indexes = {item["name"]: item for item in inspector.get_indexes("remote_sessions")}
    for name, columns, unique in (
        ("uq_remote_sessions_connect_event_id", ["connect_event_id"], True),
        ("uq_remote_sessions_disconnect_event_id", ["disconnect_event_id"], True),
        (
            "ix_remote_sessions_remote_event_identity",
            ["lease_id", "launch_reference"],
            False,
        ),
    ):
        index = session_indexes[name]
        assert list(index["column_names"]) == columns
        assert bool(index["unique"]) is unique

    receipt_indexes = {
        item["name"]: item for item in inspector.get_indexes("guacamole_event_receipts")
    }
    for name, columns in (
        ("ix_guacamole_event_receipts_remote_session", ["remote_session_id"]),
        (
            "ix_guacamole_event_receipts_terminal",
            ["event_type", "status", "committed_at"],
        ),
    ):
        index = receipt_indexes[name]
        assert list(index["column_names"]) == columns
        assert not index["unique"]

    unique_keys = {
        tuple(item["column_names"])
        for item in inspector.get_unique_constraints("guacamole_event_receipts")
    }
    unique_keys.update(
        tuple(item["column_names"]) for item in receipt_indexes.values() if item["unique"]
    )
    assert _EVENT_RECEIPT_SEMANTIC_COLUMNS in unique_keys

    created_at = next(
        item
        for item in inspector.get_columns("guacamole_event_receipts")
        if item["name"] == "created_at"
    )
    if engine.dialect.name == "mysql":
        assert getattr(created_at["type"], "fsp", None) == 6
        assert "CURRENT_TIMESTAMP(6)" in str(created_at["default"]).upper().replace(" ", "")
    else:
        assert "CURRENT_TIMESTAMP" in str(created_at["default"]).upper()


def _insert_fe01221_downgrade_blocker(engine: Engine, lease_id: bytes, kind: str) -> bytes:
    if kind == "receipt":
        receipt_id = uuid.uuid4().bytes
        receipts = Table("guacamole_event_receipts", MetaData(), autoload_with=engine)
        with engine.begin() as connection:
            connection.execute(
                receipts.insert().values(
                    event_id=receipt_id,
                    event_type="CONNECT",
                    lease_id=lease_id,
                    connection_id="synthetic-connection",
                    launch_reference="remote-launch:synthetic-migration",
                    guacamole_session_id="synthetic-migration-session",
                    ticket_digest="a" * 64,
                    browser_session_digest="b" * 64,
                    canonicalization_version="v1",
                    payload_sha256="c" * 64,
                    status="COMMITTED",
                    result_http_status=204,
                    result_code="ACCEPTED",
                )
            )
        return receipt_id

    if kind not in {"identity", "partial_fence"}:
        raise AssertionError(f"unknown synthetic downgrade blocker: {kind}")
    session_id = uuid.uuid4().bytes
    sessions = Table("remote_sessions", MetaData(), autoload_with=engine)
    values = {
        "id": session_id,
        "lease_id": lease_id,
        "guacamole_session_id": f"synthetic-migration-{uuid.uuid4().hex}",
        "connected_at": datetime(2026, 9, 20),
    }
    if kind == "identity":
        values.update(
            connect_event_id=uuid.uuid4().bytes,
            connection_id="synthetic-connection",
            launch_reference="remote-launch:synthetic-migration",
            ticket_digest="d" * 64,
            browser_session_digest="e" * 64,
        )
    else:
        # A generation without its binding fingerprint is deliberately partial.
        values["release_generation"] = 7
    with engine.begin() as connection:
        connection.execute(sessions.insert().values(**values))
    return session_id


def _exercise_fe01221_interval(
    engine: Engine,
    config: Config,
    monkeypatch,
    tmp_path: Path,
    *,
    rollback_empty_identity: bool,
) -> None:
    """M4: verify 0022→0023 evidence and only the separately bounded empty-identity rollback."""
    assert ScriptDirectory.from_config(config).get_revision(_EVENT_CONTRACT_REVISION) is not None
    _assert_migration_revision(engine, _REFRESH_REVISION)
    snapshot = _migration_evidence_snapshot(engine)
    _assert_transfer_admission(engine, enabled=False)

    command.upgrade(config, _EVENT_CONTRACT_REVISION)
    _assert_migration_revision(engine, _EVENT_CONTRACT_REVISION)
    _assert_fe01221_schema(engine, present=True)
    assert _migration_evidence_snapshot(engine) == snapshot
    _assert_transfer_admission(engine, enabled=False)

    with monkeypatch.context() as blocked_window:
        blocked_window.delenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", raising=False)
        blocked_window.delenv("FE012_21_ROLLBACK_MODE", raising=False)
        blocked_window.delenv("FE012_21_BACKUP_PROOF_FILE", raising=False)
        blocked_window.delenv("FE012_21_BACKUP_PROOF_SHA256", raising=False)
        with pytest.raises(RuntimeError, match="FE-012-21 destructive downgrade is blocked"):
            command.downgrade(config, _REFRESH_REVISION)
    _assert_migration_revision(engine, _EVENT_CONTRACT_REVISION)
    _assert_fe01221_schema(engine, present=True)
    assert _migration_evidence_snapshot(engine) == snapshot
    _assert_transfer_admission(engine, enabled=False)

    if not rollback_empty_identity:
        return

    proof = _rollback_proof(tmp_path, _EVENT_CONTRACT_REVISION)
    with monkeypatch.context() as rollback_window:
        rollback_window.setenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", "FE012_21")
        rollback_window.setenv("FE012_21_ROLLBACK_MODE", "HOST_ROLLBACK")
        rollback_window.setenv("FE012_21_BACKUP_PROOF_FILE", str(proof))
        rollback_window.setenv(
            "FE012_21_BACKUP_PROOF_SHA256", hashlib.sha256(proof.read_bytes()).hexdigest()
        )
        command.downgrade(config, _REFRESH_REVISION)
    _assert_migration_revision(engine, _REFRESH_REVISION)
    _assert_fe01221_schema(engine, present=False)
    assert _migration_evidence_snapshot(engine) == snapshot
    _assert_transfer_admission(engine, enabled=False)

    command.upgrade(config, _EVENT_CONTRACT_REVISION)
    _assert_migration_revision(engine, _EVENT_CONTRACT_REVISION)
    _assert_fe01221_schema(engine, present=True)
    assert _migration_evidence_snapshot(engine) == snapshot
    _assert_transfer_admission(engine, enabled=False)


@pytest.mark.parametrize("proof_state", ["missing", "sha-mismatch"])
def test_fe01221_backend_authorized_rollback_rejects_missing_or_mismatched_proof(
    tmp_path, monkeypatch, proof_state
) -> None:
    database_url = f"sqlite:///{(tmp_path / f'fe01221-proof-{proof_state}.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, _REFRESH_REVISION)
        _seed_terminal_migration_evidence(engine)
        command.upgrade(config, _EVENT_CONTRACT_REVISION)
        snapshot = _migration_evidence_snapshot(engine)

        monkeypatch.setenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", "FE012_21")
        monkeypatch.setenv("FE012_21_ROLLBACK_MODE", "HOST_ROLLBACK")
        if proof_state == "missing":
            monkeypatch.delenv("FE012_21_BACKUP_PROOF_FILE", raising=False)
            monkeypatch.delenv("FE012_21_BACKUP_PROOF_SHA256", raising=False)
            expected_error = "FE-012-21 downgrade requires backup provenance"
        else:
            proof = _rollback_proof(tmp_path, _EVENT_CONTRACT_REVISION)
            monkeypatch.setenv("FE012_21_BACKUP_PROOF_FILE", str(proof))
            monkeypatch.setenv("FE012_21_BACKUP_PROOF_SHA256", "0" * 64)
            expected_error = "FE-012-21 downgrade backup provenance does not match"

        with pytest.raises(RuntimeError, match=expected_error):
            command.downgrade(config, _REFRESH_REVISION)

        _assert_migration_revision(engine, _EVENT_CONTRACT_REVISION)
        _assert_fe01221_schema(engine, present=True)
        assert _migration_evidence_snapshot(engine) == snapshot
        _assert_transfer_admission(engine, enabled=True)
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_fe01221_created_at_default_compiles_with_mysql_datetime_precision() -> None:
    migration = _load_fe01221_event_contract_migration()
    created_at = Column(
        "created_at",
        migration._dt(),
        nullable=False,
        server_default=migration._current_timestamp_default("mysql"),
    )
    mysql_ddl = str(CreateColumn(created_at).compile(dialect=mysql.dialect()))
    assert "DATETIME(6)" in mysql_ddl
    assert "DEFAULT CURRENT_TIMESTAMP(6)" in mysql_ddl

    sqlite_created_at = Column(
        "created_at",
        migration._dt(),
        nullable=False,
        server_default=migration._current_timestamp_default("sqlite"),
    )
    sqlite_ddl = str(CreateColumn(sqlite_created_at).compile(dialect=sqlite.dialect()))
    assert "DEFAULT CURRENT_TIMESTAMP" in sqlite_ddl
    assert "CURRENT_TIMESTAMP(6)" not in sqlite_ddl


def _exercise_modern_interval(engine: Engine, config: Config, monkeypatch) -> None:
    """M2 protected 0022; M3 terminal evidence retention over two compatibility cycles."""
    assert ScriptDirectory.from_config(config).get_revision(_EVENT_CONTRACT_REVISION) is not None
    _assert_migration_revision(engine, _REFRESH_REVISION)
    _assert_refresh_schema(engine, present=True)
    with engine.connect() as connection:
        before = connection.execute(text("SELECT * FROM proxmox_refresh_control")).one()
    with monkeypatch.context() as protected_window:
        protected_window.delenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", raising=False)
        with pytest.raises(RuntimeError, match="Alembic downgrade is blocked"):
            command.downgrade(config, _TRANSFER_REVISION)
    _assert_migration_revision(engine, _REFRESH_REVISION)
    _assert_refresh_schema(engine, present=True)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT * FROM proxmox_refresh_control")).one() == before

    _seed_terminal_migration_evidence(engine)
    snapshot = _migration_evidence_snapshot(engine)
    _assert_transfer_admission(engine, enabled=True)
    for cycle in range(2):
        _assert_refresh_schema(engine, present=True)
        with monkeypatch.context() as disposable_window:
            disposable_window.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
            command.downgrade(config, _TRANSFER_REVISION)
            _assert_migration_revision(engine, _TRANSFER_REVISION)
            _assert_refresh_schema(engine, present=False)
            assert _migration_evidence_snapshot(engine) == snapshot
            _assert_transfer_admission(engine, enabled=cycle == 0)
            command.downgrade(config, _LEGACY_REVISION)
            _assert_migration_revision(engine, _LEGACY_REVISION)
            _assert_refresh_schema(engine, present=False)
            assert _migration_evidence_snapshot(engine) == snapshot
            _assert_transfer_admission(engine, enabled=False)
        command.upgrade(config, _REFRESH_REVISION)
        _assert_migration_revision(engine, _REFRESH_REVISION)
        _assert_refresh_schema(engine, present=True)
        assert _migration_evidence_snapshot(engine) == snapshot
        _assert_transfer_admission(engine, enabled=False)
        assert ScriptDirectory.from_config(config).get_revision(_EVENT_CONTRACT_REVISION) is not None


def test_upgrade_downgrade_and_reupgrade_on_empty_sqlite_database(tmp_path, monkeypatch) -> None:
    """M1 reversibility, M2 protected 0022, M3 evidence cycles, and M4 event contract."""
    database_url = f"sqlite:///{(tmp_path / 'domain.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)

    assert ScriptDirectory.from_config(config).get_heads() == [_BACKEND_HEAD]

    engine = create_engine(database_url)

    @event.listens_for(engine, "connect")
    def enable_fixture_foreign_keys(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    try:
        _exercise_legacy_interval(engine, config)
        command.upgrade(config, _REFRESH_REVISION)
        tables = set(inspect(engine).get_table_names())
        assert {
            "users",
            "hospitals",
            "remote_environments",
            "workspace_pools",
            "workspace_instances",
            "workspace_leases",
            "workspace_lease_slots",
            "workspace_lease_renewals",
            "workspace_lease_acquisitions",
            "guacamole_launch_intents",
            "remote_sessions",
            "audit_logs",
            "oauth_states",
            "auth_sessions",
            "sync_runs",
            "sync_errors",
            "guacamole_launch_claims",
            "guacamole_revoke_outbox",
            "workspace_lease_release_retries",
            "p2_003e_readiness_gates",
            "file_transfer_settings",
            "file_transfer_records",
            "file_transfer_outbox",
            "proxmox_refresh_control",
        } <= tables
        assert inspect(engine).get_foreign_keys("workspace_lease_release_retries") == []
        assert not WorkspaceLeaseReleaseRetry.__table__.foreign_keys
        workspace_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_instances")
        }
        assert {
            "proxmox_status",
            "proxmox_status_reason",
            "proxmox_last_synced_at",
            "proxmox_last_error_at",
            "proxmox_last_error_code",
            "observation_generation",
            "observation_applied_generation",
            "observation_settled_generation",
            "observation_binding_revision",
            "proxmox_refresh_next_attempt_at",
        } <= workspace_columns
        lease_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_leases")
        }
        assert {
            "disconnect_requested_at",
            "disconnect_request_key_hash",
            "release_generation",
            "release_retry_key_hash",
            "release_binding_fingerprint",
            "file_upload_enabled",
            "file_download_enabled",
            "transfer_directory_name",
        } <= lease_columns
        transfer_setting_columns = {
            column["name"] for column in inspect(engine).get_columns("file_transfer_settings")
        }
        assert "state_version" in transfer_setting_columns
        environment_columns = {
            column["name"] for column in inspect(engine).get_columns("remote_environments")
        }
        assert {"file_upload_enabled", "file_download_enabled"} <= environment_columns
        revoke_columns = {
            column["name"] for column in inspect(engine).get_columns("guacamole_revoke_outbox")
        }
        assert {
            "required_for_release",
            "release_generation",
            "rearm_count",
        } <= revoke_columns
        assert {
            "reuse_status",
            "reuse_verified_at",
            "reuse_verified_by",
            "reuse_verification_key_hash",
        } <= {column["name"] for column in inspect(engine).get_columns("workspace_instances")}
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260912_0022"
            )
        _exercise_modern_interval(engine, config, monkeypatch)
        assert {
            "workspace_lease_slots",
            "guacamole_launch_intents",
            "guacamole_revoke_outbox",
            "p2_003e_readiness_gates",
        } <= set(inspect(engine).get_table_names())
        _exercise_fe01221_interval(
            engine,
            config,
            monkeypatch,
            tmp_path,
            rollback_empty_identity=True,
        )
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_collaboration_migration_preserves_existing_workspaces_and_audit(tmp_path, monkeypatch):
    database_url = f"sqlite:///{(tmp_path / 'collaboration.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, _REFRESH_REVISION)
        _seed_terminal_migration_evidence(engine)
        command.upgrade(config, _LDAP_REVISION)
        before = _migration_evidence_snapshot(engine)
        historical_launch = "legacy-launch-v1"
        launch_intents = Table("guacamole_launch_intents", MetaData(), autoload_with=engine)
        with engine.begin() as connection:
            connection.execute(
                launch_intents.insert().values(
                    id=uuid.uuid4().bytes,
                    lease_id=before["workspace_leases"][0]["id"],
                    idempotency_key_hash="a" * 64,
                    request_fingerprint="b" * 64,
                    connection_id="legacy-connection",
                    launch_reference=historical_launch,
                    status="EXPIRED",
                    expires_at=datetime(2026, 8, 21),
                )
            )

        command.upgrade(config, _COLLABORATION_REVISION)
        _assert_migration_revision(engine, _COLLABORATION_REVISION)
        inspector = inspect(engine)
        assert {
            "collaboration_operations",
            "collaboration_pairing_codes",
            "collaboration_recipient_confirmations",
            "workspace_collaborations",
        } <= set(inspector.get_table_names())
        assert any(
            constraint["column_names"] == ["active_parent_id"]
            for constraint in inspector.get_unique_constraints("workspace_collaborations")
        )
        after = _migration_evidence_snapshot(engine)
        assert after["workspace_instances"][0].pop("collaboration_enabled") is False
        assert after == before

        with engine.begin() as connection:
            launch = connection.execute(
                text("SELECT launch_reference, collaboration_tracking FROM guacamole_launch_intents")
            ).one()
            assert launch == (historical_launch, 0)
            connection.execute(
                models.CollaborationOperation.__table__.insert().values(
                    id=uuid.uuid4(),
                    collaboration_id=uuid.uuid4(),
                    auth_session_id=uuid.uuid4(),
                    key_digest="a" * 64,
                    fingerprint="b" * 64,
                    kind="end",
                )
            )
        with pytest.raises(RuntimeError, match="retain collaboration audit data"):
            command.downgrade(config, _LDAP_REVISION)
        command.upgrade(config, _COLLABORATION_REVISION)
        _assert_migration_revision(engine, _COLLABORATION_REVISION)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT kind FROM collaboration_operations")).all() == [
                ("end",),
            ]
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.parametrize("interrupted", [False, True])
def test_domain_self_service_migration_preserves_legacy_state_and_guards_downgrade(
    tmp_path, monkeypatch, interrupted
):
    database_url = f"sqlite:///{(tmp_path / 'domain-self-service.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)
    user_id, object_guid = uuid.uuid4(), uuid.uuid4()
    enrolled_at = datetime(2026, 11, 26, 5, 0, 0, 123456)
    directory_id = str(uuid.uuid4())
    provenance = "self_enrolled_at"
    try:
        command.upgrade(config, _ACCESS_GROUP_REVISION)
        with engine.begin() as connection:
            require_ldap_schema(inspect(connection), connection, revision=_ACCESS_GROUP_REVISION)
            connection.execute(
                models.User.__table__.insert().values(
                    id=user_id, name="Synthetic Domain Operator", role=models.UserRole.OPERATOR
                )
            )
            states = Table("ldap_identity_states", MetaData(), autoload_with=connection)
            connection.execute(
                states.insert().values(
                    user_id=user_id.bytes,
                    directory_id=directory_id,
                    object_guid=object_guid.bytes,
                    login_name="operator@synthetic.invalid",
                    failed_attempts=2,
                )
            )
            if interrupted:
                connection.execute(
                    text("ALTER TABLE ldap_identity_states ADD COLUMN self_enrolled_at DATETIME")
                )

        command.upgrade(config, _DOMAIN_SELF_SERVICE_REVISION)
        _assert_migration_revision(engine, _DOMAIN_SELF_SERVICE_REVISION)
        with engine.connect() as connection:
            inspector = inspect(connection)
            require_ldap_schema(inspector, connection, revision=_DOMAIN_SELF_SERVICE_REVISION)
            marker = next(
                col
                for col in inspector.get_columns("ldap_identity_states")
                if col["name"] == provenance
            )
            assert marker["nullable"] and marker["default"] is None
        with Session(engine) as session:
            state = session.get(models.LdapIdentityState, user_id)
            assert state is not None
            assert state.object_guid == object_guid and state.failed_attempts == 2
            assert state.self_enrolled_at is None

        command.downgrade(config, _ACCESS_GROUP_REVISION)
        _assert_migration_revision(engine, _ACCESS_GROUP_REVISION)
        with engine.connect() as connection:
            require_ldap_schema(inspect(connection), connection, revision=_ACCESS_GROUP_REVISION)
        command.upgrade(config, _DOMAIN_SELF_SERVICE_REVISION)
        with Session(engine) as session:
            state = session.get(models.LdapIdentityState, user_id)
            assert state is not None and state.directory_id == directory_id
            state.self_enrolled_at = enrolled_at
            session.commit()
        with pytest.raises(RuntimeError, match="Self-service domain users"):
            command.downgrade(config, _ACCESS_GROUP_REVISION)
        _assert_migration_revision(engine, _DOMAIN_SELF_SERVICE_REVISION)
        with Session(engine) as session:
            assert session.get(models.LdapIdentityState, user_id).self_enrolled_at == enrolled_at
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_vm_power_head_preserves_settings_and_observations(tmp_path, monkeypatch):
    from app.settings_schema import require_settings_schema
    from app.vm_power_schema import power_schema_definition, require_power_schema

    url = f"sqlite:///{(tmp_path / 'power-release.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(config, _BACKEND_SETTINGS)
        with engine.begin() as conn:
            conn.execute(models.WorkspaceDurationPolicy.__table__.insert().values(
                id=1, revision=3, options_minutes=[60, 120], default_request_minutes=120,
                default_renew_minutes=60, max_minutes=240,
            ))
            conn.execute(text(
                "INSERT INTO browser_certificate_observations(id,observed_at,expires_at) "
                "VALUES (1,'2026-01-01 03:01:00','2026-12-01 02:00:00')"
            ))
        command.upgrade(config, _BACKEND_HEAD)
        _assert_migration_revision(engine, _BACKEND_HEAD)
        require_settings_schema(inspect(engine), _BACKEND_HEAD)
        require_power_schema(inspect(engine), _BACKEND_HEAD)
        tables, _, _ = power_schema_definition()
        with engine.connect() as conn:
            for name in tables:
                assert conn.scalar(text(f"SELECT COUNT(*) FROM {name}")) == 0
            assert conn.scalar(text("SELECT revision FROM workspace_duration_policy")) == 3
            assert conn.scalar(text("SELECT COUNT(*) FROM browser_certificate_observations")) == 1
        command.downgrade(config, _BACKEND_SETTINGS)
        require_settings_schema(inspect(engine), _BACKEND_SETTINGS)
        assert not any(inspect(engine).has_table(t) for t in tables)
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_asset_power_upgrade_preserves_pilot_opt_out_without_arming_idle_assets(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'asset-preferences.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(config, "20261127_0033")
        _seed_terminal_migration_evidence(engine)
        with engine.begin() as conn:
            asset, env = conn.execute(text("SELECT id, dedicated_environment_id FROM workspace_instances")).one()
            other = uuid.uuid4().bytes
            conn.execute(text("""
                INSERT INTO workspace_instances(id,dedicated_environment_id,proxmox_node,
                  proxmox_vm_id,vm_name,status) VALUES(:id,:env,'pilot',45002,'synthetic','AVAILABLE')
            """), {"id": other, "env": env})
            for key, rev in ((asset, 2), (other, 0)):
                conn.execute(text("""
                    INSERT INTO vm_power_controls(instance_id,enabled,revision,node,vm_id,
                      connection_id,target_digest,capability_observed_at,phase)
                    VALUES(:key,0,:rev,'pilot',45002,'fixture',:digest,CURRENT_TIMESTAMP,'ONLINE')
                """), {"key": key, "rev": rev, "digest": "a" * 64})
            # Simulate MySQL having already committed the first additive DDL.
            conn.execute(text("ALTER TABLE workspace_instances ADD COLUMN vm_power_enabled BOOLEAN NOT NULL DEFAULT 1"))
        command.upgrade(config, "20261127_0034")
        with engine.begin() as conn:
            observed = conn.execute(text(
                "SELECT id, vm_power_enabled, vm_power_revision FROM workspace_instances"
            )).all()
            assert {(key, bool(enabled), rev) for key, enabled, rev in observed} == {
                (asset, False, 2), (other, True, 0),
            }
            assert conn.scalar(text("SELECT COUNT(*) FROM vm_power_controls WHERE idle_due_at IS NOT NULL")) == 0
        with pytest.raises(RuntimeError, match="Stored asset power preferences"):
            command.downgrade(config, "20261127_0033")
        _assert_migration_revision(engine, "20261127_0034")
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_settings_upgrade_resumes_after_partial_ddl_and_preserves_policy(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'settings-migration.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(config, _DOMAIN_SELF_SERVICE_REVISION)
        models.WorkspaceDurationPolicy.__table__.create(engine)
        command.upgrade(config, _BACKEND_SETTINGS)
        from app.settings_schema import require_settings_schema

        require_settings_schema(inspect(engine), _BACKEND_SETTINGS)
        command.downgrade(config, _DOMAIN_SELF_SERVICE_REVISION)
        command.upgrade(config, _BACKEND_SETTINGS)
        with engine.begin() as conn:
            conn.execute(models.WorkspaceDurationPolicy.__table__.insert().values(
                id=1, revision=1, options_minutes=[60], default_request_minutes=60,
                default_renew_minutes=60, max_minutes=60,
            ))
        with pytest.raises(RuntimeError, match="Stored workspace duration policy"):
            command.downgrade(config, _DOMAIN_SELF_SERVICE_REVISION)
        _assert_migration_revision(engine, _BACKEND_SETTINGS)
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT revision FROM workspace_duration_policy")) == 1
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_hospital_asset_migration_preserves_and_backfills_legacy_config(tmp_path, monkeypatch):
    database_url = f"sqlite:///{(tmp_path / 'asset-lists.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, _COLLABORATION_REVISION)
        _seed_terminal_migration_evidence(engine)
        before = _migration_evidence_snapshot(engine)
        metadata = MetaData()
        environments = Table("remote_environments", metadata, autoload_with=engine)
        pool = Table("workspace_pools", metadata, autoload_with=engine)
        instances = Table("workspace_instances", metadata, autoload_with=engine)
        dedicated_env = before["remote_environments"][0]["id"]
        dedicated_asset = before["workspace_instances"][0]["id"]
        hospital = before["hospitals"][0]["id"]
        pool_id, pooled_asset, first, second, empty = [uuid.uuid4().bytes for _ in range(5)]
        with engine.begin() as connection:
            connection.execute(
                pool.insert().values(id=pool_id, name="synthetic-pool", pool_type="SHARED")
            )
            for env_id, name in ((first, "synthetic-A"), (second, "synthetic-B"), (empty, "empty")):
                connection.execute(
                    environments.insert().values(
                        id=env_id,
                        hospital_id=hospital,
                        name=name,
                        environment_type="TEST",
                        workspace_policy="DEDICATED" if env_id == empty else "POOL",
                        workspace_pool_id=None if env_id == empty else pool_id,
                        status="CONFIGURING",
                    )
                )
            connection.execute(
                instances.insert().values(
                    id=pooled_asset,
                    pool_id=pool_id,
                    vm_name="pooled-synthetic",
                    proxmox_node="synthetic",
                    proxmox_vm_id=9988,
                    status="MAINTENANCE",
                )
            )

        command.upgrade(config, _ASSET_LIST_REVISION)
        _assert_migration_revision(engine, _ASSET_LIST_REVISION)
        with engine.connect() as connection:
            assert set(
                connection.execute(
                    text(
                        "SELECT remote_environment_id, workspace_instance_id FROM remote_environment_assets"
                    )
                )
            ) == {(dedicated_env, dedicated_asset), (first, pooled_asset), (second, pooled_asset)}
            assert connection.execute(
                text("SELECT DISTINCT asset_list_enabled FROM remote_environments")
            ).all() == [(1,)]
            assert connection.execute(
                text("SELECT workspace_instance_id, remote_environment_id FROM workspace_leases")
            ).all() == [(dedicated_asset, dedicated_env)]
        _assert_migration_integrity(engine)
        command.downgrade(config, _COLLABORATION_REVISION)
        _assert_migration_revision(engine, _COLLABORATION_REVISION)
        assert "remote_environment_assets" not in inspect(engine).get_table_names()
        command.upgrade(config, _ASSET_LIST_REVISION)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO remote_environment_assets (remote_environment_id, workspace_instance_id)"
                    " VALUES (:environment_id, :asset_id)"
                ),
                {"environment_id": second, "asset_id": dedicated_asset},
            )
        with pytest.raises(RuntimeError, match="Changed hospital asset lists"):
            command.downgrade(config, _COLLABORATION_REVISION)
        _assert_migration_revision(engine, _ASSET_LIST_REVISION)
        assert "remote_environment_assets" in inspect(engine).get_table_names()
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.parametrize("in_flight", [False, True, "partial_pending"])
def test_fe01220_rejected_downgrade_keeps_schema_and_revision(
    tmp_path, monkeypatch, in_flight
) -> None:
    database_url = f"sqlite:///{(tmp_path / 'fe01220-retention.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    monkeypatch.delenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", raising=False)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, _REFRESH_REVISION)
        if in_flight:
            monkeypatch.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE proxmox_refresh_control SET pending_generation=1 WHERE id=1"
                        if in_flight is True
                        else "UPDATE proxmox_refresh_control "
                        "SET pending_owner_hash='incomplete' WHERE id=1"
                    )
                )
        with engine.connect() as connection:
            control_before = connection.execute(text("SELECT * FROM proxmox_refresh_control")).one()
        with pytest.raises(RuntimeError, match="downgrade"):
            command.downgrade(config, _TRANSFER_REVISION)
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260912_0022"
            )
            if in_flight is True:
                assert (
                    connection.execute(
                        text("SELECT pending_generation FROM proxmox_refresh_control WHERE id=1")
                    ).scalar_one()
                    == 1
                )
            assert (
                connection.execute(text("SELECT * FROM proxmox_refresh_control")).one()
                == control_before
            )
        assert "observation_settled_generation" in {
            column["name"] for column in inspect(engine).get_columns("workspace_instances")
        }
        assert "proxmox_refresh_control" in inspect(engine).get_table_names()
        assert not inspect(engine).has_table("guacamole_event_receipts")
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.parametrize("blocker", ["receipt", "identity", "partial_fence"])
def test_fe01221_downgrade_with_event_data_keeps_schema_and_rows(
    tmp_path, monkeypatch, blocker
) -> None:
    database_url = f"sqlite:///{(tmp_path / f'fe01221-{blocker}.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)

    @event.listens_for(engine, "connect")
    def enable_fixture_foreign_keys(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    try:
        command.upgrade(config, _REFRESH_REVISION)
        _seed_terminal_migration_evidence(engine)
        command.upgrade(config, _EVENT_CONTRACT_REVISION)
        with engine.connect() as connection:
            lease_id = connection.execute(text("SELECT id FROM workspace_leases")).scalar_one()
        snapshot = _migration_evidence_snapshot(engine)
        blocker_id = _insert_fe01221_downgrade_blocker(engine, lease_id, blocker)
        proof = _rollback_proof(tmp_path, _EVENT_CONTRACT_REVISION)
        monkeypatch.setenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", "FE012_21")
        monkeypatch.setenv("FE012_21_ROLLBACK_MODE", "HOST_ROLLBACK")
        monkeypatch.setenv("FE012_21_BACKUP_PROOF_FILE", str(proof))
        monkeypatch.setenv(
            "FE012_21_BACKUP_PROOF_SHA256", hashlib.sha256(proof.read_bytes()).hexdigest()
        )

        with pytest.raises(
            RuntimeError,
            match="FE-012-21 downgrade is blocked while event identity data exists",
        ):
            command.downgrade(config, _REFRESH_REVISION)

        _assert_migration_revision(engine, _EVENT_CONTRACT_REVISION)
        _assert_fe01221_schema(engine, present=True)
        assert _migration_evidence_snapshot(engine) == snapshot
        _assert_transfer_admission(engine, enabled=True)
        with engine.connect() as connection:
            if blocker == "receipt":
                assert (
                    connection.execute(
                        text("SELECT COUNT(*) FROM guacamole_event_receipts WHERE event_id=:id"),
                        {"id": blocker_id},
                    ).scalar_one()
                    == 1
                )
            elif blocker == "identity":
                retained = connection.execute(
                    text(
                        "SELECT connect_event_id, connection_id, ticket_digest "
                        "FROM remote_sessions WHERE id=:id"
                    ),
                    {"id": blocker_id},
                ).one()
                assert retained[0] is not None
                assert retained[1:] == ("synthetic-connection", "d" * 64)
            else:
                assert connection.execute(
                    text(
                        "SELECT release_generation, release_binding_fingerprint "
                        "FROM remote_sessions WHERE id=:id"
                    ),
                    {"id": blocker_id},
                ).one() == (7, None)
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_fe01221_backend_head_preserves_fe01220_downgrade_guard(tmp_path, monkeypatch) -> None:
    """0023 can return to 0022, whose own in-flight guard still protects 0021."""
    database_url = f"sqlite:///{(tmp_path / 'fe01221-f20-guard.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, _EVENT_CONTRACT_REVISION)
        _assert_migration_revision(engine, _EVENT_CONTRACT_REVISION)
        proof = _rollback_proof(tmp_path, _EVENT_CONTRACT_REVISION)
        with monkeypatch.context() as f21_window:
            f21_window.setenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", "FE012_21")
            f21_window.setenv("FE012_21_ROLLBACK_MODE", "HOST_ROLLBACK")
            f21_window.setenv("FE012_21_BACKUP_PROOF_FILE", str(proof))
            f21_window.setenv(
                "FE012_21_BACKUP_PROOF_SHA256", hashlib.sha256(proof.read_bytes()).hexdigest()
            )
            command.downgrade(config, _REFRESH_REVISION)

        _assert_migration_revision(engine, _REFRESH_REVISION)
        _assert_fe01221_schema(engine, present=False)
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE proxmox_refresh_control SET pending_generation=1 WHERE id=1")
            )
        monkeypatch.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
        with engine.connect() as connection:
            control_before = connection.execute(text("SELECT * FROM proxmox_refresh_control")).one()
        tables_before = set(inspect(engine).get_table_names())
        workspace_columns_before = {
            item["name"] for item in inspect(engine).get_columns("workspace_instances")
        }

        with pytest.raises(
            RuntimeError,
            match=(
                "FE-012-20 destructive downgrade requires no refresh owner, "
                "claim, or pending settlement"
            ),
        ):
            command.downgrade(config, _TRANSFER_REVISION)

        _assert_migration_revision(engine, _REFRESH_REVISION)
        _assert_fe01221_schema(engine, present=False)
        assert set(inspect(engine).get_table_names()) == tables_before
        assert {
            item["name"] for item in inspect(engine).get_columns("workspace_instances")
        } == workspace_columns_before
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT * FROM proxmox_refresh_control")).one()
                == control_before
            )
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_fe009a_downgrade_and_reupgrade_retains_release_fence_data(tmp_path, monkeypatch) -> None:
    """ADR-0061 rollback is additive: recovery evidence must survive downgrade."""

    database_url = f"sqlite:///{(tmp_path / 'fe009a-retention.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    command.upgrade(config, _REFRESH_REVISION)
    lease_id = uuid.uuid4().bytes
    outbox_id = uuid.uuid4().bytes
    with create_engine(database_url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO workspace_leases "
                "(id, workspace_instance_id, remote_environment_id, user_id, status, "
                "started_at, expected_end_at, version, release_generation, release_retry_key_hash, "
                "release_binding_fingerprint) "
                "VALUES (:id, :instance_id, :environment_id, :user_id, 'RELEASING', "
                "'2026-08-20 00:00:00', '2026-08-20 04:00:00', 9, 9, :retry_hash, :fingerprint)"
            ),
            {
                "id": lease_id,
                "instance_id": uuid.uuid4().bytes,
                "environment_id": uuid.uuid4().bytes,
                "user_id": uuid.uuid4().bytes,
                "retry_hash": "a" * 64,
                "fingerprint": "b" * 64,
            },
        )
        connection.execute(
            text(
                "UPDATE workspace_leases SET file_upload_enabled = 1, "
                "file_download_enabled = 1 WHERE id = :id"
            ),
            {"id": lease_id},
        )
        connection.execute(
            text(
                "UPDATE file_transfer_settings SET kill_switch_enabled = 0, "
                "state_version = 9 WHERE id = 'global'"
            )
        )
        connection.execute(
            text(
                "INSERT INTO guacamole_revoke_outbox "
                "(id, lease_id, launch_reference, reason, status, required_for_release, "
                "release_generation, rearm_count) VALUES "
                "(:id, :lease_id, 'remote-launch:retained', 'LEASE_RELEASED', "
                "'DEAD_LETTER', 1, 9, 2)"
            ),
            {"id": outbox_id, "lease_id": lease_id},
        )

    with monkeypatch.context() as destructive_window:
        destructive_window.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
        command.downgrade(config, _LEGACY_REVISION)
    engine = create_engine(database_url)
    try:
        lease_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_leases")
        }
        outbox_columns = {
            column["name"] for column in inspect(engine).get_columns("guacamole_revoke_outbox")
        }
        assert {
            "release_generation",
            "release_retry_key_hash",
            "release_binding_fingerprint",
        } <= lease_columns
        assert {"required_for_release", "release_generation", "rearm_count"} <= outbox_columns
        with engine.connect() as connection:
            retained = connection.execute(
                text(
                    "SELECT release_generation, release_retry_key_hash, "
                    "release_binding_fingerprint "
                    "FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one()
            assert retained == (9, "a" * 64, "b" * 64)
            retained_outbox = connection.execute(
                text(
                    "SELECT required_for_release, release_generation, rearm_count "
                    "FROM guacamole_revoke_outbox WHERE id = :id"
                ),
                {"id": outbox_id},
            ).one()
            assert retained_outbox == (1, 9, 2)
            assert connection.execute(
                text(
                    "SELECT file_upload_enabled, file_download_enabled "
                    "FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one() == (0, 0)
            assert connection.execute(
                text(
                    "SELECT kill_switch_enabled, state_version "
                    "FROM file_transfer_settings WHERE id = 'global'"
                )
            ).one() == (1, 9)
    finally:
        engine.dispose()

    command.upgrade(config, _REFRESH_REVISION)
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == _REFRESH_REVISION
            )
            assert not inspect(engine).has_table("guacamole_event_receipts")
            assert connection.execute(
                text(
                    "SELECT release_generation, release_retry_key_hash, "
                    "release_binding_fingerprint FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one() == (9, "a" * 64, "b" * 64)
            assert (
                connection.execute(
                    text("SELECT rearm_count FROM guacamole_revoke_outbox WHERE id = :id"),
                    {"id": outbox_id},
                ).scalar_one()
                == 2
            )
            assert connection.execute(
                text(
                    "SELECT file_upload_enabled, file_download_enabled "
                    "FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one() == (0, 0)
            assert connection.execute(
                text(
                    "SELECT kill_switch_enabled, state_version "
                    "FROM file_transfer_settings WHERE id = 'global'"
                )
            ).one() == (1, 9)
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_fe009a_migration_only_fences_provable_current_release_rows(tmp_path, monkeypatch) -> None:
    """Historical reconnect dead letters remain housekeeping during backfill."""

    database_url = f"sqlite:///{(tmp_path / 'fe009a-backfill.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    command.upgrade(config, "20260814_0016")
    lease_id = uuid.uuid4().bytes
    historical_id = uuid.uuid4().bytes
    current_id = uuid.uuid4().bytes
    with create_engine(database_url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO workspace_leases "
                "(id, workspace_instance_id, remote_environment_id, user_id, status, "
                "started_at, expected_end_at, version, last_activity_at) VALUES "
                "(:id, :instance_id, :environment_id, :user_id, 'RELEASING', "
                "'2026-08-20 00:00:00', '2026-08-20 04:00:00', 7, '2026-08-20 00:10:00')"
            ),
            {
                "id": lease_id,
                "instance_id": uuid.uuid4().bytes,
                "environment_id": uuid.uuid4().bytes,
                "user_id": uuid.uuid4().bytes,
            },
        )
        for row_id, reference, reason, status in (
            (
                historical_id,
                "remote-launch:historical-reconnect",
                "NEW_SESSION_AFTER_DISCONNECT",
                "DEAD_LETTER",
            ),
            (current_id, "remote-launch:current-release", "LEASE_RELEASED", "SUCCEEDED"),
        ):
            connection.execute(
                text(
                    "INSERT INTO guacamole_revoke_outbox "
                    "(id, lease_id, launch_reference, reason, status) VALUES "
                    "(:id, :lease_id, :reference, :reason, :status)"
                ),
                {
                    "id": row_id,
                    "lease_id": lease_id,
                    "reference": reference,
                    "reason": reason,
                    "status": status,
                },
            )

    command.upgrade(config, "20260820_0017")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            rows = {
                row[0]: row[1:]
                for row in connection.execute(
                    text(
                        "SELECT launch_reference, required_for_release, release_generation "
                        "FROM guacamole_revoke_outbox WHERE lease_id = :lease_id"
                    ),
                    {"lease_id": lease_id},
                )
            }
            assert rows["remote-launch:historical-reconnect"] == (0, None)
            assert rows["remote-launch:current-release"] == (1, 7)
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(
    os.getenv("RUN_MYSQL_RUNTIME_TESTS") != "1",
    reason="live MySQL migration probes are enabled only by ubuntu-validate.sh",
)
def test_upgrade_downgrade_and_reupgrade_on_live_mysql(
    monkeypatch, record_property, tmp_path
) -> None:
    """Witness actual Alembic connections through M1–M4; finish at 0023.

    Only a PM-authorized empty disposable schema may enter this opt-in test.
    M4 checks a blocked rollback and never performs a valid MySQL downgrade.
    """
    get_settings.cache_clear()
    database_url = get_settings().database_url.get_secret_value()
    engine = create_engine(database_url)
    try:
        assert engine.dialect.name == "mysql", "isolated MySQL schema required"
        assert engine.url.username and engine.url.username.lower() != "root", "non-root required"
        with engine.connect() as connection:
            assert str(connection.scalar(text("SELECT VERSION()"))).startswith("8.4.")
        config = _alembic_config(database_url)
        with _migration_fk_witness(monkeypatch) as witness:
            _exercise_legacy_interval(engine, config)
            command.upgrade(config, _REFRESH_REVISION)
            _exercise_modern_interval(engine, config, monkeypatch)
            _exercise_fe01221_interval(
                engine,
                config,
                monkeypatch,
                tmp_path,
                rollback_empty_identity=False,
            )
            summary = witness.summary()
        record_property("alembic_fk_witness", json.dumps(summary, sort_keys=True))
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_migration_config_uses_utc_session_for_mysql(monkeypatch) -> None:
    # The runtime test uses a synthetic URL; the actual MySQL connection is an
    # execution-environment check.  Verify the configuration is still the
    # required PyMySQL/utf8mb4 form without opening a network connection.
    database_url = "mysql+pymysql://test:test@127.0.0.1:3306/remote_ops?charset=utf8mb4"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    assert get_settings().database_url.get_secret_value().endswith("charset=utf8mb4")
    get_settings.cache_clear()


def test_lease_status_migration_translates_legacy_active_rows(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'legacy-lease.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    command.upgrade(config, "20260731_0004")
    lease_id = uuid.uuid4().bytes
    with create_engine(database_url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO workspace_leases "
                "(id, workspace_instance_id, remote_environment_id, user_id, status, "
                "started_at, expected_end_at) "
                "VALUES (:id, :instance_id, :environment_id, :user_id, 'ACTIVE', "
                "'2026-08-01 00:00:00', '2026-08-01 04:00:00')"
            ),
            {
                "id": lease_id,
                "instance_id": uuid.uuid4().bytes,
                "environment_id": uuid.uuid4().bytes,
                "user_id": uuid.uuid4().bytes,
            },
        )
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT status FROM workspace_leases WHERE id = :id"), {"id": lease_id}
                ).scalar_one()
                == "LEASED"
            )
    finally:
        engine.dispose()
        get_settings.cache_clear()

def test_snapshot_migration_resumes_safely_and_downgrade_retains_owned_history(tmp_path, monkeypatch):
    from app.vm_snapshot_schema import require_vm_snapshot_schema

    url = f"sqlite:///{(tmp_path / 'snapshots.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(config,"20261127_0034")
        _seed_terminal_migration_evidence(engine)
        with engine.begin() as conn:
            before=conn.execute(text("SELECT id,vm_power_enabled,vm_power_revision FROM workspace_instances")).all()
            # First DDL statement has already committed; emulate retry of this exact upgrade.
            models.VmSnapshotCapability.__table__.create(conn)
        command.upgrade(config,"20261127_0035")
        require_vm_snapshot_schema(inspect(engine),"20261127_0035")
        with engine.begin() as conn:
            assert before == conn.execute(text("SELECT id,vm_power_enabled,vm_power_revision FROM workspace_instances")).all()
            assert conn.scalar(text("SELECT COUNT(*) FROM vm_snapshot_operations"))==0
            asset,env=conn.execute(text("SELECT id,dedicated_environment_id FROM workspace_instances")).one()
            actor=conn.scalar(text("SELECT id FROM users LIMIT 1"))
            key=uuid.uuid4().bytes
            conn.execute(text("INSERT INTO vm_snapshot_operations "
                "(id,snapshot_id,instance_id,environment_id,actor_id,target_digest,action,state,purpose,created_at,updated_at) "
                "VALUES (:id,:id,:asset,:env,:actor,:digest,'CREATE','SUCCEEDED','fixture',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"),
                dict(id=key,asset=asset,env=env,actor=actor,digest="d"*64))
        with pytest.raises(RuntimeError,match="snapshot ownership"):
            command.downgrade(config,"20261127_0034")
        _assert_migration_revision(engine,"20261127_0035")
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT COUNT(*) FROM vm_snapshot_operations"))==1
            stored=conn.execute(text("SELECT * FROM vm_snapshot_operations")).all()
            # MySQL can leave the complete empty DDL from an interrupted upgrade.
            models.VmSnapshotScopeBinding.__table__.create(conn)
        command.upgrade(config,_BACKEND_HEAD)
        from app.vm_snapshot_schema import require_snapshot_scope_schema
        require_snapshot_scope_schema(inspect(engine),_BACKEND_HEAD)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT * FROM vm_snapshot_operations")).all()==stored
            assert conn.scalar(text("SELECT COUNT(*) FROM vm_snapshot_scope_bindings"))==0
        command.downgrade(config,"20261127_0035")
        assert not inspect(engine).has_table("vm_snapshot_scope_bindings")
        command.upgrade(config,_BACKEND_HEAD)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO vm_snapshot_scope_bindings(operation_id,scope_fingerprint) VALUES(:id,:digest)"),
                         dict(id=key,digest="c"*64))
        with pytest.raises(RuntimeError,match="ownership bindings"):
            command.downgrade(config,"20261127_0035")
        # The empty named-rule layer can be removed. The 0036 snapshot ownership guard
        # then stops the next downgrade at the revision that still owns these bindings.
        _assert_migration_revision(engine,"20261127_0036")
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT COUNT(*) FROM vm_snapshot_scope_bindings")) == 1
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_lease_allocation_migration_preserves_history_and_resumes(tmp_path, monkeypatch):
    from app.lease_allocation_schema import require_lease_allocation_schema

    previous_revision = "20261204_0037"
    url = f"sqlite:///{(tmp_path / 'lease-allocations.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(config, previous_revision)
        _seed_terminal_migration_evidence(engine)
        with engine.begin() as conn:
            before = conn.execute(
                text("SELECT id, workspace_instance_id, status FROM workspace_leases")
            ).one()
            conn.execute(
                text("ALTER TABLE workspace_leases ADD COLUMN allocated_proxmox_vm_id INTEGER")
            )
        command.upgrade(config, "20261208_0038")
        _assert_migration_revision(engine, "20261208_0038")
        require_lease_allocation_schema(inspect(engine), "20261208_0038")
        with engine.begin() as conn:
            assert conn.execute(
                text(
                    "SELECT id, workspace_instance_id, status, allocated_proxmox_vm_id, "
                    "allocated_vm_name FROM workspace_leases"
                )
            ).one() == (*before, None, None)
            conn.execute(
                text(
                    "UPDATE workspace_leases SET allocated_proxmox_vm_id = 111, "
                    "allocated_vm_name = 'fixture asset'"
                )
            )
        with pytest.raises(RuntimeError, match="Retain recorded lease allocations"):
            command.downgrade(config, previous_revision)
        _assert_migration_revision(engine, "20261208_0038")
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT allocated_proxmox_vm_id, allocated_vm_name FROM workspace_leases")
            ).one() == (111, "fixture asset")
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_access_info_migration_keeps_private_addresses_and_rejects_loss(tmp_path, monkeypatch):
    from app.access_info_schema import ACCESS_COLUMNS, require_access_info_schema

    url = f"sqlite:///{(tmp_path / 'access-info.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    previous = "20261208_0038"
    try:
        command.upgrade(config, previous)
        _seed_terminal_migration_evidence(engine)
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE remote_environments SET vpn_entry='private', bastion_url='old'")
            )
            conn.execute(
                text("ALTER TABLE remote_environments ADD COLUMN bastion_name VARCHAR(128)")
            )
        command.upgrade(config, "20261222_0039")
        require_access_info_schema(inspect(engine), "20261222_0039")
        with engine.connect() as conn:
            assert conn.execute(
                text(
                    "SELECT vpn_entry,bastion_url,access_vpn_entry,bastion_name,"
                    "access_bastion_url FROM remote_environments"
                )
            ).one() == ("private", "old", None, None, None)
        command.downgrade(config, previous)
        assert not set(ACCESS_COLUMNS).intersection(
            c["name"] for c in inspect(engine).get_columns("remote_environments")
        )
        command.upgrade(config, "20261222_0039")
        with engine.begin() as conn:
            conn.execute(text("UPDATE remote_environments SET bastion_name='example'"))
        with pytest.raises(RuntimeError, match="Retain published"):
            command.downgrade(config, previous)
        _assert_migration_revision(engine, "20261222_0039")
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_capacity_migration_resumes_empty_partial_and_blocks_unsafe_rollback(tmp_path, monkeypatch):
    from app.vm_capacity_schema import capacity_tables, require_vm_capacity_schema
    from app.workspaces.capacity import CapacityNode

    url = f"sqlite:///{(tmp_path / 'capacity.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    previous = "20261222_0039"
    try:
        command.upgrade(config, previous)
        _seed_terminal_migration_evidence(engine)
        with engine.begin() as conn:
            before = conn.execute(text("SELECT * FROM workspace_instances")).all()
            CapacityNode.__table__.create(conn)
        command.upgrade(config, "head")
        require_vm_capacity_schema(inspect(engine), _BACKEND_HEAD)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT * FROM workspace_instances")).all() == before
            for table in capacity_tables():
                assert conn.scalar(text(f"SELECT COUNT(*) FROM {table}")) == 0
        command.downgrade(config, previous)
        assert not set(capacity_tables()).intersection(inspect(engine).get_table_names())
        command.upgrade(config, "head")
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO workspace_lease_acquisitions "
                "(id,user_id,idempotency_key_hash,request_fingerprint,result_error_code) "
                "SELECT randomblob(16),id,'key','request','WORKSPACE_STARTING' FROM users LIMIT 1"
            ))
        with pytest.raises(RuntimeError, match="VM_NETWORK_DOWNGRADE_BUSY"):
            command.downgrade(config, previous)
        _assert_migration_revision(engine, _BACKEND_HEAD)
        with engine.begin() as conn:
            conn.execute(text("UPDATE workspace_lease_acquisitions SET result_error_code='WORKSPACE_START_FAILED'"))
            conn.execute(text(
                "INSERT INTO vm_network_waits "
                "(request_id,instance_id,first_instance_id,due_at,address_seen,budget_seconds,cold,finished) "
                "VALUES (randomblob(16),randomblob(16),randomblob(16),CURRENT_TIMESTAMP,0,300,0,1)"
            ))
        with pytest.raises(RuntimeError, match="VM_NETWORK_RETAIN_WITH_COMPATIBLE_RELEASE"):
            command.downgrade(config, previous)
        _assert_migration_revision(engine, _BACKEND_HEAD)
        from app.proxmox.schema_contract import require_unused_network
        from app.tasks.vm_power import main as power_main

        with pytest.raises(SystemExit, match="RETAINED_POWER_DISABLED"):
            power_main()
        with engine.begin() as conn:
            with pytest.raises(RuntimeError, match="RETAINED_NETWORK_DATA_PRESENT"):
                require_unused_network(conn, _BACKEND_HEAD)
            assert conn.scalar(text("SELECT COUNT(*) FROM vm_network_waits")) == 1
            conn.execute(text("DELETE FROM vm_network_waits"))
            require_unused_network(conn, _BACKEND_HEAD)
            conn.execute(CapacityNode.__table__.insert().values(node="synthetic"))
        with pytest.raises(RuntimeError, match="VM_CAPACITY_RETAIN_WITH_COMPATIBLE_RELEASE"):
            command.downgrade(config, previous)
        _assert_migration_revision(engine, "20261224_0040")
        require_vm_capacity_schema(inspect(engine), "20261224_0040")
    finally:
        engine.dispose()
        get_settings.cache_clear()
