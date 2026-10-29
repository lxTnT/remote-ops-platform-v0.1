"""Native facts for the finite C2 Backend 0024 -> 0025 deployment transition.

No application imports: before migration the source image/schema remains the
only authority. Secret expansion is confined to the exact database container.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from .core import (
    ReleaseError,
    atomic_write,
    canonical_bytes,
    read_ordinary,
    read_private_json,
    sha256,
)
from .config import parse_env
from .schema_versions import BACKEND_0024, BACKEND_0025, BACKEND_0026, BACKEND_0027, spec_schema_pair

SOURCE_HEAD = "20261003_0024"
TARGET_HEAD = "20261016_0025"
WRITERS = ("api", "sync-worker", "revoke-worker", "proxmox-refresh-worker")
DATA = ("app-mysql", "gateway-db", "guac-db", "guacd")
LEGACY_SOURCE = "a60e446f5d46bad32cf2c326b1da2c3d42fab8c6"
LEGACY_API_IMAGE = "sha256:54492cd6d30583925d3170004602d73ab2e727255ee82edd4a1e358acc9a8257"
LEGACY_COMMANDS = {
    "sync-worker": ["python", "-m", "app.tasks.feishu_sync_scheduler"],
    "revoke-worker": ["remote-ops-guacamole-revoke-worker"],
}


def fail(code):
    raise ReleaseError(code)


def _stop_stdout_matches(raw, cid):
    # Docker 29 writes this fixed CLI deprecation message to stdout. Retain
    # the original bytes and admit only its exact form plus the full CID.
    return raw in (
        (cid + "\n").encode(),
        ("Flag --time has been deprecated, use --timeout instead\n" + cid + "\n").encode(),
    )


class _DockerUnixConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


class _StopEventRecorder:
    """Persist live, project-filtered native events before issuing a stop."""

    ACTIONS = (
        "kill",
        "die",
        "stop",
        "start",
        "restart",
        "oom",
        "pause",
        "unpause",
        "destroy",
    )

    def __init__(self, directory, project, operation_id):
        self.connection = _DockerUnixConnection("docker", timeout=5)
        filters = json.dumps(
            {
                "label": ["com.docker.compose.project=" + project],
                "event": list(self.ACTIONS),
            },
            separators=(",", ":"),
        )
        self.connection.request(
            "GET", "/v1.52/events?" + urlencode({"filters": filters})
        )
        self.response = self.connection.getresponse()
        if self.response.status != 200:
            self.connection.close()
            fail("SCHEMA_STOP_EVENT_SUBSCRIPTION_UNCONFIRMED")
        self.connection.sock.settimeout(None)
        self.directory = directory
        self.path = directory / ("stop-events-" + str(uuid.uuid4()) + ".jsonl")
        fd = os.open(
            self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        self.stream = os.fdopen(fd, "wb", buffering=0)
        self.items = []
        self.error = None
        self.closing = False
        self.lock = threading.Lock()
        self.ready = {
            "operation_id": operation_id,
            "project": project,
            "http_status": 200,
            "ready_at_ns": time.time_ns(),
            "event_path": str(self.path),
        }
        atomic_write(
            self.path.with_suffix(".ready.json"),
            canonical_bytes(self.ready),
            replace=False,
        )
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        try:
            while True:
                raw = self.response.readline(65537)
                if not raw:
                    break
                if len(raw) > 65536:
                    raise ValueError()
                value = json.loads(raw)
                actor = value.get("Actor") or {}
                attrs = actor.get("Attributes") or {}
                item = {
                    "id": actor.get("ID"),
                    "action": value.get("Action"),
                    "time_ns": value.get("timeNano"),
                    "role": attrs.get("com.docker.compose.service"),
                    "signal": attrs.get("signal"),
                    "exit_code": attrs.get("exitCode"),
                }
                if (
                    not re.fullmatch("[0-9a-f]{64}", item["id"] or "")
                    or item["action"] not in self.ACTIONS
                    or type(item["time_ns"]) is not int
                ):
                    raise ValueError()
                with self.lock:
                    if len(self.items) >= 4096:
                        raise ValueError()
                    self.stream.write(canonical_bytes(item))
                    os.fsync(self.stream.fileno())
                    self.items.append(item)
            if not self.closing:
                self.error = "STREAM_ENDED"
        except Exception:
            if not self.closing:
                self.error = "STREAM_FAILED"

    def snapshot(self):
        if self.error:
            fail("SCHEMA_STOP_EVENT_COVERAGE_UNKNOWN")
        with self.lock:
            return list(self.items)

    def wait_stopped(self, cid):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            events = self.snapshot()
            if {x["action"] for x in events if x["id"] == cid} >= {"stop", "die"}:
                return events
            time.sleep(0.05)
        fail("SCHEMA_STOP_NATIVE_EVENTS_INCOMPLETE")

    def close(self):
        self.closing = True
        try:
            self.connection.sock.shutdown(socket.SHUT_RDWR)
        except (OSError, AttributeError):
            pass
        self.connection.close()
        self.thread.join(3)
        self.stream.close()


class NativeSchemaTransition:
    def __init__(self, plan, directory: Path, *, docker="docker", runner=None):
        self.plan = plan
        self.spec = plan.metadata["schema_transition"]
        self.source_head, self.target_head = spec_schema_pair(self.spec)
        self.directory = Path(directory)
        self.docker = docker
        self.runner = runner or subprocess.run
        self.stop_events = None
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.directory.chmod(0o700)
        self.values = parse_env(
            read_ordinary(
                Path(self.spec["source"]["root"]) / ".env", private=True
            ).decode()
        )

    def run(self, args, *, timeout=30, stdout=None):
        try:
            r = self.runner(
                [self.docker, *args],
                stdout=stdout or subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
            if r.returncode:
                fail("SCHEMA_NATIVE_COMMAND_FAILED")
            return r.stdout
        except (OSError, subprocess.TimeoutExpired):
            fail("SCHEMA_NATIVE_COMMAND_UNKNOWN")

    def inspect(self, identity):
        rows = json.loads(self.run(["inspect", identity]))
        if not isinstance(rows, list) or len(rows) != 1:
            fail("SCHEMA_OBJECT_IDENTITY_INVALID")
        return rows[0]

    def service(self, role):
        ids = (
            self.run(
                [
                    "ps",
                    "-aq",
                    "--no-trunc",
                    "--filter",
                    "label=com.docker.compose.project=" + self.plan.project,
                    "--filter",
                    "label=com.docker.compose.service=" + role,
                ]
            )
            .decode()
            .split()
        )
        if len(ids) != 1 or not re.fullmatch("[0-9a-f]{64}", ids[0]):
            fail("SCHEMA_OBJECT_IDENTITY_INVALID")
        row = self.inspect(ids[0])
        labels = row.get("Config", {}).get("Labels") or {}
        if (
            labels.get("com.docker.compose.service") != role
            or labels.get("com.docker.compose.project") != self.plan.project
        ):
            fail("SCHEMA_OBJECT_IDENTITY_INVALID")
        return row

    @staticmethod
    def identity(row):
        return {
            "id": row["Id"],
            "image_id": row["Image"],
            "mounts": sorted(
                (
                    {
                        key: item.get(key)
                        for key in ("Type", "Source", "Destination", "RW", "Name")
                    }
                    for item in row.get("Mounts", [])
                ),
                key=lambda item: (
                    item["Destination"] or "",
                    item["Type"] or "",
                    item["Source"] or "",
                ),
            ),
            "networks": {
                k: v.get("NetworkID")
                for k, v in row.get("NetworkSettings", {}).get("Networks", {}).items()
            },
        }

    def mysql_argv(self, query):
        db = self.spec["database"]
        cid = db["id"]
        row = self.inspect(cid)
        labels = row.get("Config", {}).get("Labels") or {}
        if (
            self.identity(row) != db
            or not row["State"]["Running"]
            or labels.get("com.docker.compose.project") != self.plan.project
            or labels.get("com.docker.compose.service") != "app-mysql"
        ):
            fail("SCHEMA_DATABASE_IDENTITY_CHANGED")
        return [
            "exec",
            cid,
            "sh",
            "-eu",
            "-c",
            'MYSQL_PWD="$(cat /run/secrets/app_db_root_password)"; export MYSQL_PWD; exec mysql --protocol=TCP --host=127.0.0.1 --user=root --batch --skip-column-names "$@"',
            "remoteops-schema-read",
            "--connect-timeout=5",
            "--database=" + self.values["APP_MYSQL_DATABASE"],
            "--execute=SET SESSION lock_wait_timeout=30;SET SESSION MAX_EXECUTION_TIME=60000;"
            + query,
        ]

    def sql(self, query):
        return self.run(self.mysql_argv(query), timeout=90)

    def schema(self):
        raw = self.sql(
            "SELECT version_num FROM alembic_version;SELECT COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>') FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='workspace_instances' AND COLUMN_NAME='registration_source_marker';"
        )
        rows = raw.decode().splitlines()
        if not rows:
            fail("SCHEMA_HEAD_UNAVAILABLE")
        if rows[0] == BACKEND_0024 and len(rows) == 1:
            return {"head": BACKEND_0024, "marker": None}
        if rows[0] in {BACKEND_0025, BACKEND_0026, BACKEND_0027} and rows[1:] == ["varchar(36)\tYES\t<NULL>"]:
            if rows[0] in {BACKEND_0026, BACKEND_0027}:
                self._validate_onboarding_schema()
            if rows[0] == BACKEND_0027:
                self._validate_ldap_schema()
            return {"head": rows[0], "marker": "nullable-varchar36-default-null"}
        fail("SCHEMA_STATE_UNEXPECTED")

    def _validate_onboarding_schema(self):
        """Read the exact additive 026 layout without importing target writers."""
        names = {
            "resource_onboarding_operations": {
                "id", "actor_user_id", "operation_key", "mode", "proxmox_node",
                "proxmox_vm_id", "pve_selection_marker", "source_version_marker", "pool_id",
                "dedicated_environment_id", "compatibility_key", "instance_id",
                "active_reservation", "connection_id", "result_instance_id",
                "metadata_fingerprint", "retry_of", "status", "stage", "reason_code",
                "last_host_sequence", "credentials_received", "created_at", "updated_at",
            },
            "guacamole_maintenance_fence": {
                "scope", "holder_operation_id", "generation", "phase", "acquired_at", "released_at",
            },
        }
        raw = self.sql(
            "SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
            "('resource_onboarding_operations','guacamole_maintenance_fence') "
            "ORDER BY TABLE_NAME,ORDINAL_POSITION;"
        ).decode().splitlines()
        columns = {table: {} for table in names}
        for line in raw:
            pieces = line.split("\t")
            if len(pieces) != 4 or pieces[0] not in columns or pieces[1] in columns[pieces[0]]:
                fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
            columns[pieces[0]][pieces[1]] = (pieces[2].lower(), pieces[3])
        if any(set(columns[table]) != expected for table, expected in names.items()):
            fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
        op = columns["resource_onboarding_operations"]
        nullable = {"source_version_marker", "pool_id", "dedicated_environment_id", "compatibility_key", "instance_id", "active_reservation", "connection_id", "result_instance_id", "retry_of"}
        if any(value[1] != ("YES" if name in nullable else "NO") for name, value in op.items()):
            fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
        for name in ("id", "actor_user_id", "pool_id", "dedicated_environment_id", "instance_id", "result_instance_id", "retry_of"):
            if op[name][0] != "binary(16)":
                fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
        for name, kind in {
            "operation_key":"varchar(36)", "proxmox_node":"varchar(128)",
            "pve_selection_marker":"char(64)", "source_version_marker":"char(36)",
            "compatibility_key":"varchar(255)", "connection_id":"varchar(255)",
            "metadata_fingerprint":"char(64)", "reason_code":"varchar(64)",
            "last_host_sequence":"bigint", "credentials_received":"tinyint(1)",
            "active_reservation":"tinyint(1)", "created_at":"datetime(6)", "updated_at":"datetime(6)",
        }.items():
            if op[name][0] != kind:
                fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
        if op["proxmox_vm_id"][0] not in {"int", "int(11)"}:
            fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
        expected_enums = {
            "mode": {"create", "credential_update"},
            "status": {"awaiting_input", "queued", "waiting_for_idle", "applying", "registering", "completed", "failed", "needs_attention"},
            "stage": {"awaiting_input", "accepted", "waiting_for_idle", "preparing", "staging", "applying_catalog", "verifying_java", "activating", "registering", "registered", "ending_maintenance", "completed", "failed", "needs_attention"},
        }
        for name, expected in expected_enums.items():
            kind = op[name][0]
            if not kind.startswith("enum(") or not kind.endswith(")") or set(re.findall(r"'([a-z_]+)'", kind)) != expected:
                fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
        fence = columns["guacamole_maintenance_fence"]
        for name, kind in {"scope":"varchar(32)", "holder_operation_id":"binary(16)", "generation":"bigint", "phase":"varchar(32)", "acquired_at":"datetime(6)", "released_at":"datetime(6)"}.items():
            if fence[name] != (kind, "YES" if name in {"holder_operation_id","acquired_at","released_at"} else "NO"):
                fail("SCHEMA_ONBOARDING_LAYOUT_INVALID")
        index_rows = self.sql(
            "SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX SEPARATOR ',') "
            "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
            "('resource_onboarding_operations','guacamole_maintenance_fence') GROUP BY TABLE_NAME,INDEX_NAME,NON_UNIQUE;"
        ).decode().splitlines()
        indexes = set()
        for line in index_rows:
            pieces = line.split("\t")
            if len(pieces) != 4:
                fail("SCHEMA_ONBOARDING_INDEX_INVALID")
            indexes.add((pieces[0], pieces[2], pieces[3]))
        required = {
            ("resource_onboarding_operations", "0", "id"),
            ("resource_onboarding_operations", "0", "actor_user_id,operation_key"),
            ("resource_onboarding_operations", "0", "proxmox_node,proxmox_vm_id,active_reservation"),
            ("resource_onboarding_operations", "0", "instance_id,active_reservation"),
            ("resource_onboarding_operations", "1", "proxmox_node,proxmox_vm_id,status"),
            ("resource_onboarding_operations", "1", "status,created_at"),
            ("resource_onboarding_operations", "1", "result_instance_id"),
            ("resource_onboarding_operations", "1", "instance_id,status"),
            ("guacamole_maintenance_fence", "0", "scope"),
        }
        if not required <= indexes:
            fail("SCHEMA_ONBOARDING_INDEX_INVALID")
        valid = self.sql(
            "SELECT COUNT(*) FROM guacamole_maintenance_fence;"
            "SELECT COUNT(*) FROM guacamole_maintenance_fence WHERE scope='GLOBAL' AND generation>=0 AND "
            "((holder_operation_id IS NULL AND phase='IDLE') OR "
            "(holder_operation_id IS NOT NULL AND generation>0 AND phase IN ('APPLYING','REGISTERING','ENDING_MAINTENANCE') "
            "AND EXISTS (SELECT 1 FROM resource_onboarding_operations o WHERE o.id=holder_operation_id AND o.active_reservation=1 AND o.status NOT IN ('COMPLETED','FAILED'))));"
        ).decode().splitlines()
        if valid != ["1", "1"]:
            fail("SCHEMA_ONBOARDING_FENCE_INVALID")

    def _validate_ldap_schema(self):
        expected = {
            "ldap_identity_states": {
                "user_id": ("binary(16)", "NO"),
                "directory_id": ("varchar(36)", "NO"),
                "object_guid": ("binary(16)", "NO"),
                "login_name": ("varchar(320)", "NO"),
                "failed_attempts": ("int", "NO"),
                "locked_until": ("datetime(6)", "YES"),
                "created_at": ("datetime(6)", "NO"),
                "updated_at": ("datetime(6)", "NO"),
            },
            "ldap_source_limits": {
                "source_hash": ("varchar(64)", "NO"),
                "window_started_at": ("datetime(6)", "NO"),
                "attempts": ("int", "NO"),
            },
            "auth_admin_guard": {"id": ("int", "NO")},
            "auth_sessions": {
                "ldap_verified_at": ("datetime(6)", "YES"),
                "ldap_identity_key": ("varchar(73)", "YES"),
            },
        }
        raw = (
            self.sql(
                "SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND (TABLE_NAME IN ('ldap_identity_states','ldap_source_limits','auth_admin_guard') "
                "OR (TABLE_NAME='auth_sessions' AND COLUMN_NAME IN ('ldap_verified_at','ldap_identity_key'))) ORDER BY TABLE_NAME,ORDINAL_POSITION;"
            )
            .decode()
            .splitlines()
        )
        actual = {t: {} for t in expected}
        for line in raw:
            parts = line.split("\t")
            if len(parts) != 4 or parts[0] not in actual or parts[1] in actual[parts[0]]:
                fail("SCHEMA_LDAP_LAYOUT_INVALID")
            kind = re.sub(r"^int\(\d+\)$", "int", parts[2].lower())
            actual[parts[0]][parts[1]] = (kind, parts[3])
        if actual != expected:
            fail("SCHEMA_LDAP_LAYOUT_INVALID")
        indexes = (
            self.sql(
                "SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
                "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
                "('ldap_identity_states','ldap_source_limits','auth_admin_guard') GROUP BY TABLE_NAME,INDEX_NAME,NON_UNIQUE;"
            )
            .decode()
            .splitlines()
        )
        facts = {tuple(row.split("\t")) for row in indexes}
        required = {
            ("ldap_identity_states", "PRIMARY", "0", "user_id"),
            (
                "ldap_identity_states",
                "uq_ldap_identity_subject",
                "0",
                "directory_id,object_guid",
            ),
            ("ldap_source_limits", "PRIMARY", "0", "source_hash"),
            ("auth_admin_guard", "PRIMARY", "0", "id"),
        }
        if not required <= facts:
            fail("SCHEMA_LDAP_LAYOUT_INVALID")
        foreign = self.sql(
            "SELECT COUNT(*) FROM information_schema.REFERENTIAL_CONSTRAINTS r JOIN information_schema.KEY_COLUMN_USAGE k "
            "ON r.CONSTRAINT_SCHEMA=k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME=k.CONSTRAINT_NAME AND r.TABLE_NAME=k.TABLE_NAME "
            "WHERE r.CONSTRAINT_SCHEMA=DATABASE() AND r.TABLE_NAME='ldap_identity_states' AND k.COLUMN_NAME='user_id' "
            "AND k.REFERENCED_TABLE_NAME='users' AND k.REFERENCED_COLUMN_NAME='id' AND r.DELETE_RULE IN ('RESTRICT','NO ACTION');"
        ).strip()
        if foreign != b"1":
            fail("SCHEMA_LDAP_LAYOUT_INVALID")
        defaults = (
            self.sql(
                "SELECT TABLE_NAME,COLUMN_NAME,COALESCE(COLUMN_DEFAULT,'<NULL>') FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND (TABLE_NAME IN ('ldap_identity_states','ldap_source_limits','auth_admin_guard') "
                "OR (TABLE_NAME='auth_sessions' AND COLUMN_NAME IN ('ldap_verified_at','ldap_identity_key')));"
            )
            .decode()
            .splitlines()
        )
        expected_defaults = {
            (table, column): (
                "0"
                if column == "failed_attempts"
                else "current_timestamp(6)"
                if column in {"created_at", "updated_at"}
                else "<NULL>"
            )
            for table, fields in expected.items()
            for column in fields
        }
        if {
            tuple(row.split("\t")[:2]): row.split("\t")[-1].strip("'\"").lower()
            for row in defaults
        } != {key: value.lower() for key, value in expected_defaults.items()}:
            fail("SCHEMA_LDAP_LAYOUT_INVALID")
        options = self.sql(
            "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
            "('ldap_identity_states','ldap_source_limits','auth_admin_guard') AND ENGINE='InnoDB' AND TABLE_COLLATION LIKE 'utf8mb4%';"
        ).strip()
        if options != b"3" or self.sql("SELECT id FROM auth_admin_guard;").strip() != b"1":
            fail("SCHEMA_LDAP_LAYOUT_INVALID")

    def assert_no_activity(self):
        queries = [
            "SELECT COUNT(*) FROM workspace_lease_slots",
            "SELECT COUNT(*) FROM workspace_leases WHERE status IS NULL OR BINARY status NOT IN ('RELEASED','EXPIRED','FORCE_RELEASED')",
            "SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL",
            "SELECT COUNT(*) FROM guacamole_launch_intents WHERE status IS NULL OR BINARY status NOT IN ('FAILED','EXPIRED')",
            "SELECT COUNT(*) FROM guacamole_launch_claims WHERE state IS NULL OR BINARY state IN ('COMMITTED','CONSUMED') OR (BINARY state='AUTHORIZED' AND (claim_expires_at IS NULL OR claim_expires_at>UTC_TIMESTAMP(6))) OR BINARY state NOT IN ('AUTHORIZED','COMMITTED','CONSUMED','CANCELLED')",
            "SELECT COUNT(*) FROM sync_runs WHERE status IS NULL OR BINARY status NOT IN ('SUCCEEDED','PARTIAL','SOURCE_UNAVAILABLE','FAILED')",
            "SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE status IS NULL OR BINARY status<>'SUCCEEDED'",
            "SELECT COUNT(*) FROM file_transfer_records WHERE status IS NULL OR BINARY status NOT IN ('COMPLETED','FAILED','CANCELLED')",
            "SELECT COUNT(*) FROM file_transfer_outbox WHERE status IS NULL OR BINARY status<>'DELIVERED'",
            "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_mysql_thread_id<>CONNECTION_ID()",
        ]
        if getattr(self,'source_head',SOURCE_HEAD)==BACKEND_0026:
            # Completed human RDP history must be retained, not cleared to
            # satisfy an upgrade guard. Consumed claims are safe only with
            # a terminal owning lease and the independent global session,
            # launch, revoke and slot zero-activity checks above.
            queries[4] = ("SELECT COUNT(*) FROM guacamole_launch_claims c WHERE c.state IS NULL "
                "OR BINARY c.state NOT IN ('AUTHORIZED','COMMITTED','CONSUMED','CANCELLED') "
                "OR (BINARY c.state='AUTHORIZED' AND (c.claim_expires_at IS NULL OR c.claim_expires_at>UTC_TIMESTAMP(6))) "
                "OR (BINARY c.state IN ('COMMITTED','CONSUMED') AND NOT EXISTS "
                "(SELECT 1 FROM workspace_leases l WHERE l.id=c.lease_id AND BINARY l.status IN ('RELEASED','EXPIRED','FORCE_RELEASED')))")
            queries.extend([
                "SELECT COUNT(*) FROM resource_onboarding_operations WHERE active_reservation=1",
                "SELECT COUNT(*) FROM guacamole_maintenance_fence WHERE phase<>'IDLE' OR holder_operation_id IS NOT NULL",
            ])
        # Schema-specific queue names/columns are fixed in this source, never supplied by a caller.
        raw = self.sql(";".join(queries) + ";").decode().splitlines()
        if raw != ["0"] * len(queries):
            fail("SCHEMA_WRITER_ACTIVITY_PRESENT")

    def data_digest(self):
        """Stream deterministic existing columns; no row values are stored/logged."""
        source_head = getattr(self, "source_head", SOURCE_HEAD)
        if source_head == BACKEND_0024:
            exclusions = " AND NOT (TABLE_NAME='workspace_instances' AND COLUMN_NAME='registration_source_marker')"
        elif source_head == BACKEND_0025:
            # The 025 marker is existing business provenance. Only the two
            # additive 026 tables are absent from the source data projection.
            exclusions = " AND TABLE_NAME NOT IN ('resource_onboarding_operations','guacamole_maintenance_fence')"
        else:
            # Preserve all existing 026 business/onboarding rows. Only the
            # reviewed additive 027 fields/tables are absent on the source.
            exclusions = (" AND TABLE_NAME NOT IN ('ldap_identity_states','ldap_source_limits','auth_admin_guard')"
                          " AND NOT (TABLE_NAME='auth_sessions' AND COLUMN_NAME IN ('ldap_verified_at','ldap_identity_key'))")
        rows = (
            self.sql(
                "SELECT TABLE_NAME,COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME<>'alembic_version'" + exclusions + " ORDER BY TABLE_NAME,ORDINAL_POSITION;"
            )
            .decode()
            .splitlines()
        )
        tables = {}
        for line in rows:
            table, column = line.split("\t")
            if not re.fullmatch("[A-Za-z0-9_]+", table) or not re.fullmatch(
                "[A-Za-z0-9_]+", column
            ):
                fail("SCHEMA_COLUMN_IDENTITY_INVALID")
            tables.setdefault(table, []).append(column)
        result = {}
        for table, columns in tables.items():
            encoded = [
                "IF(`"
                + x
                + "` IS NULL,'N',CONCAT('V',HEX(CAST(`"
                + x
                + "` AS BINARY))))"
                for x in columns
            ]
            names = ",".join(encoded)
            order = ",".join(encoded)
            h = hashlib.sha256()
            size = 0
            # mysql batch escaping keeps row boundaries stable; only the hash survives.
            with tempfile.TemporaryFile(dir=self.directory) as stream:
                self.run(
                    self.mysql_argv(
                        "SELECT "
                        + names
                        + " FROM `"
                        + table
                        + "` ORDER BY "
                        + order
                        + ";"
                    ),
                    timeout=120,
                    stdout=stream,
                )
                stream.seek(0)
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(block)
                    size += len(block)
            result[table] = {"sha256": h.hexdigest(), "bytes": size, "columns": columns}
        return result

    def snapshot(self):
        self.assert_writer_inventory()
        self.assert_no_activity()
        return {
            "schema": self.schema(),
            "data": self.data_digest(),
            "data_objects": {role: self.identity(self.service(role)) for role in DATA},
            "data_lifetimes": {
                role: self._stop_state(self.service(role)) for role in DATA
            },
            "writers": {role: self.identity(self.service(role)) for role in WRITERS},
        }

    def assert_writer_inventory(self):
        expected = {self.service(role)["Id"] for role in WRITERS} | {
            self.spec["database"]["id"]
        }
        for network in self.spec["database"]["networks"]:
            ids = (
                self.run(["ps", "-q", "--no-trunc", "--filter", "network=" + network])
                .decode()
                .split()
            )
            for cid in ids:
                if cid in expected:
                    continue
                row = self.inspect(cid)
                env = dict(
                    x.split("=", 1) for x in row["Config"].get("Env", []) if "=" in x
                )
                if env.get("APP_DATABASE_NAME") == self.values[
                    "APP_MYSQL_DATABASE"
                ] or any(
                    x.get("Destination")
                    in {
                        "/run/secrets/app_db_password",
                        "/run/secrets/app_db_root_password",
                    }
                    for x in row.get("Mounts", [])
                ):
                    fail("SCHEMA_UNPLANNED_DATABASE_WRITER")

    @staticmethod
    def _stop_state(row):
        return {
            "identity": NativeSchemaTransition.identity(row),
            "started_at": row["State"].get("StartedAt"),
            "restart_count": row.get("RestartCount"),
            "pid": row["State"].get("Pid"),
            "running": row["State"].get("Running"),
            "entrypoint": row["Config"].get("Entrypoint"),
            "cmd": row["Config"].get("Cmd"),
            "stop_signal": row["Config"].get("StopSignal"),
            "stop_timeout": row["Config"].get("StopTimeout"),
        }

    def _legacy_stop_policy(self):
        if self.spec["source"]["source_commit"] != LEGACY_SOURCE:
            return None
        path = self.directory.parents[2] / "legacy-worker-stop-approval.json"
        if not path.exists():
            return None
        raw = read_ordinary(path, private=True)
        policy = json.loads(raw)
        if (
            policy.get("version") != 1
            or policy.get("approved_by") != "PM"
            or policy.get("contract") != "A60_CONTROLLED_NON_GRACEFUL_QUIESCENCE_V1"
            or policy.get("source_commit") != LEGACY_SOURCE
            or policy.get("source_root") != self.spec["source"]["root"]
            or policy.get("environment") != self.plan.environment
            or policy.get("project") != self.plan.project
            or policy.get("api_image_id") != self.spec["source"]["image_id"]
            or policy.get("api_image_id") != LEGACY_API_IMAGE
            or set(policy.get("roles", {})) != set(LEGACY_COMMANDS)
        ):
            fail("SCHEMA_LEGACY_STOP_APPROVAL_INVALID")
        for role, cmd in LEGACY_COMMANDS.items():
            item = policy["roles"][role]
            if (
                item.get("cmd") != cmd
                or item.get("stop_signal") not in (None, "")
                or item.get("entrypoint") != ["/usr/local/bin/remote-ops-app-entrypoint"]
                or item.get("python_executable") != "/usr/local/bin/python3.12"
            ):
                fail("SCHEMA_LEGACY_STOP_APPROVAL_INVALID")
        return {"path": str(path), "sha256": sha256(raw), "scope": policy}

    def _assert_disable_proof(self):
        value = read_private_json(self.directory / "control-native-disable.json")
        if (
            value.get("operation_id") != self.plan.operation_id
            or value.get("action") != "disable"
            or value.get("plan_sha256") != sha256(canonical_bytes(self.plan.as_dict()))
            or value.get("status") != "PASS"
            or value.get("code") != "DISABLE_DRAIN_CONFIRMED"
            or value.get("fields", {}).get("RESULT") != "PASS"
        ):
            fail("SCHEMA_STOP_DISABLE_PROOF_INVALID")
        worker = self.service("proxmox-refresh-worker")
        if worker["State"]["Running"] or worker["State"].get("ExitCode") != 0:
            fail("SCHEMA_STOP_DISABLE_PROOF_INVALID")
        if (
            self.sql(
                "SELECT enabled,(pending_instance_id IS NULL AND pending_generation IS NULL AND pending_owner_hash IS NULL AND pending_binding_revision IS NULL AND pending_binding_hash IS NULL AND pending_deadline IS NULL) FROM proxmox_refresh_control WHERE id=1;"
            ).strip()
            != b"0\t1"
        ):
            fail("SCHEMA_STOP_ADMISSION_OR_INFLIGHT_UNKNOWN")
        return sha256(canonical_bytes(value))

    def _start_stop_recorder(self):
        if self.stop_events is None:
            self.stop_events = _StopEventRecorder(
                self.directory, self.plan.project, self.plan.operation_id
            )
        return self.stop_events

    def close_stop_recorder(self):
        if self.stop_events is not None:
            self.stop_events.close()
            self.stop_events = None

    def bind_stop_lock(self, lock):
        lock.assert_valid()
        self.stop_parent_lock = lock

    def _daemon_force_proof(self, cid, start_ns, end_ns):
        result = self.runner(
            [
                "journalctl",
                "-u",
                "docker.service",
                "--since",
                "@" + str(start_ns // 10**9 - 1),
                "--until",
                "@" + str(end_ns // 10**9 + 1),
                "-o",
                "json",
                "--no-pager",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        if result.returncode or len(result.stdout) > 8 * 1024 * 1024:
            fail("SCHEMA_STOP_DAEMON_PROOF_MISSING")
        records = []
        for line in result.stdout.decode().splitlines():
            item = json.loads(line)
            message = item.get("MESSAGE", "")
            stamp = int(item.get("__REALTIME_TIMESTAMP", "0")) * 1000
            if (
                cid in message
                and "failed to exit within 1m0s of signal 15" in message
                and "force" in message
                and start_ns <= stamp <= end_ns
            ):
                records.append(
                    {"time_ns": stamp, "message_sha256": sha256(message.encode())}
                )
        if len(records) != 1:
            fail("SCHEMA_STOP_DAEMON_PROOF_MISSING")
        return records[0]

    def stop_writers(self, baseline, *, parent_lock=None):
        if parent_lock is None:
            fail("SCHEMA_STOP_PARENT_LOCK_REQUIRED")
        parent_lock.assert_valid()
        self.bind_stop_lock(parent_lock)
        if (self.directory / "writer-stop-intent.json").exists():
            return self.confirm_stopped(baseline)
        self.assert_writer_inventory()
        self.assert_objects(baseline)
        disable = self._assert_disable_proof()
        policy = self._legacy_stop_policy()
        rows = {role: self.service(role) for role in WRITERS}
        source_scope = None
        if policy:
            from .source_material import verify_source_workers
            source_scope = verify_source_workers(
                self, {role: rows[role] for role in LEGACY_COMMANDS}
            )
        for role, row in rows.items():
            if self.identity(row) != baseline["writers"][role]:
                fail("SCHEMA_WRITER_IDENTITY_CHANGED")
            if role != "proxmox-refresh-worker" and (
                not row["State"]["Running"] or row["State"].get("OOMKilled")
            ):
                fail("SCHEMA_WRITER_STOP_PRESTATE_INVALID")
            if policy and role in LEGACY_COMMANDS:
                item = policy["scope"]["roles"][role]
                image = self.inspect(row["Image"])
                exe = (
                    self.run(["exec", row["Id"], "readlink", "/proc/1/exe"])
                    .decode()
                    .strip()
                )
                if (
                    row["Image"] != policy["scope"]["api_image_id"]
                    or row["Config"].get("Cmd") != item["cmd"]
                    or row["Config"].get("Entrypoint") != item["entrypoint"]
                    or row["Config"].get("StopSignal") not in (None, "")
                    or exe != item["python_executable"]
                    or image["Config"].get("Entrypoint") != item["entrypoint"]
                    or image["Config"]
                    .get("Labels", {})
                    .get("org.opencontainers.image.revision")
                    != LEGACY_SOURCE
                ):
                    fail("SCHEMA_LEGACY_STOP_SOURCE_MISMATCH")
        recorder = self._start_stop_recorder()
        intent = {
            "version": 1,
            "operation_id": self.plan.operation_id,
            "plan_sha256": sha256(canonical_bytes(self.plan.as_dict())),
            "database": self.spec["database"],
            "source": self.spec["source"],
            "source_scope": source_scope,
            "legacy_policy": policy,
            "disable_proof_sha256": disable,
            "high_lock_path": str(parent_lock.path),
            "writer_states": {
                role: self._stop_state(row) for role, row in rows.items()
            },
            "stop_parameters": {"seconds": 60, "default_signal": 15},
            "event_ready": recorder.ready,
        }
        atomic_write(
            self.directory / "writer-stop-intent.json",
            canonical_bytes(intent),
            replace=False,
        )
        for role, row in rows.items():
            parent_lock.assert_valid()
            if not row["State"]["Running"]:
                continue
            if self._stop_state(self.service(role)) != intent["writer_states"][role]:
                fail("SCHEMA_WRITER_IDENTITY_CHANGED")
            invocation = {
                "operation_id": self.plan.operation_id,
                "role": role,
                "intent_sha256": sha256(canonical_bytes(intent)),
                "argv": [self.docker, "stop", "--time", "60", row["Id"]],
                "issued_at_ns": time.time_ns(),
            }
            atomic_write(
                self.directory / ("stop-" + role + "-issued.json"),
                canonical_bytes(invocation),
                replace=False,
            )
            before = time.monotonic_ns()
            try:
                result = self.runner(
                    invocation["argv"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=75,
                )
            except (OSError, subprocess.TimeoutExpired):
                fail("SCHEMA_WRITER_STOP_NATIVE_UNKNOWN")
            atomic_write(
                self.directory / ("stop-" + role + "-stdout.private"),
                result.stdout,
                replace=False,
            )
            atomic_write(
                self.directory / ("stop-" + role + "-stderr.private"),
                result.stderr,
                replace=False,
            )
            end = time.time_ns()
            events = recorder.wait_stopped(row["Id"])
            post = self.service(role)
            record = {
                "invocation": invocation,
                "native_exit": result.returncode,
                "stdout_sha256": sha256(result.stdout),
                "stdout_matches_cid": _stop_stdout_matches(result.stdout, row["Id"]),
                "elapsed_ns": time.monotonic_ns() - before,
                "ended_at_ns": end,
                "post_state": self._stop_state(post),
                "exit_code": post["State"].get("ExitCode"),
                "oom": post["State"].get("OOMKilled"),
                "events": [e for e in events if e["id"] == row["Id"]],
                "event_path": str(recorder.path),
                "kind": "NATIVE_EXIT_ZERO",
            }
            if record["exit_code"] == 137:
                if not policy or role not in LEGACY_COMMANDS:
                    fail("SCHEMA_WRITER_STOP_UNCONFIRMED")
                record["force_proof"] = self._daemon_force_proof(
                    row["Id"], invocation["issued_at_ns"], end
                )
                record["kind"] = "A60_CONTROLLED_NON_GRACEFUL_TERMINATED"
            atomic_write(
                self.directory / ("stop-" + role + "-result.json"),
                canonical_bytes(record),
                replace=False,
            )
        return self.confirm_stopped(baseline)

    def confirm_stopped(self, baseline):
        lock = getattr(self, "stop_parent_lock", None)
        if lock is None:
            fail("SCHEMA_STOP_PARENT_LOCK_REQUIRED")
        lock.assert_valid()
        intent = read_private_json(self.directory / "writer-stop-intent.json")
        if (
            intent.get("operation_id") != self.plan.operation_id
            or intent.get("plan_sha256") != sha256(canonical_bytes(self.plan.as_dict()))
            or intent.get("database") != self.spec["database"]
            or intent.get("disable_proof_sha256") != self._assert_disable_proof()
            or intent.get("high_lock_path") != str(lock.path)
        ):
            fail("SCHEMA_STOP_INTENT_CHANGED")
        policy = self._legacy_stop_policy()
        if policy != intent.get("legacy_policy"):
            fail("SCHEMA_LEGACY_STOP_APPROVAL_CHANGED")
        if policy:
            from .source_material import verify_source_workers
            scope = verify_source_workers(
                self, {role: self.service(role) for role in LEGACY_COMMANDS}
            )
            if not intent.get("source_scope") or scope != intent["source_scope"]:
                fail("SCHEMA_SOURCE_SCOPE_PROOF_CHANGED")
        self._start_stop_recorder()
        if policy and self.stop_events.ready != intent.get("event_ready"):
            # A new observer cannot establish what happened while the original
            # process was absent. Confirmation remains read-only; never restop.
            fail("SCHEMA_STOP_EVENT_COVERAGE_GAP")
        ready = intent.get("event_ready", {})
        event_path = Path(ready.get("event_path", ""))
        if (
            event_path.parent != self.directory
            or not re.fullmatch(r"stop-events-[0-9a-f-]{36}\.jsonl", event_path.name)
            or ready.get("operation_id") != self.plan.operation_id
            or ready.get("project") != self.plan.project
            or ready.get("http_status") != 200
            or read_private_json(event_path.with_suffix(".ready.json")) != ready
        ):
            fail("SCHEMA_STOP_EVENT_ORIGIN_INVALID")
        persisted_events = [
            json.loads(line)
            for line in read_ordinary(event_path, private=True).splitlines() if line
        ]
        self.assert_writer_inventory()
        self.assert_objects(baseline)
        for role in WRITERS:
            row = self.service(role)
            initial = intent["writer_states"][role]
            if (
                self.identity(row) != baseline["writers"][role]
                or row["State"]["Running"]
                or row["State"].get("Pid") != 0
                or row["State"].get("Status") != "exited"
                or row["State"].get("OOMKilled") is not False
                or row["State"].get("StartedAt") != initial["started_at"]
                or row.get("RestartCount") != initial["restart_count"]
            ):
                fail("SCHEMA_WRITER_STOP_UNCONFIRMED")
            if not initial["running"]:
                if role != "proxmox-refresh-worker" or row["State"]["ExitCode"] != 0:
                    fail("SCHEMA_WRITER_STOP_UNCONFIRMED")
                continue
            result = read_private_json(
                self.directory / ("stop-" + role + "-result.json")
            )
            invocation = read_private_json(
                self.directory / ("stop-" + role + "-issued.json")
            )
            if (
                result.get("invocation") != invocation
                or invocation.get("intent_sha256") != sha256(canonical_bytes(intent))
                or invocation.get("operation_id") != self.plan.operation_id
                or invocation.get("role") != role
                or invocation.get("argv")
                != [self.docker, "stop", "--time", "60", row["Id"]]
                or result.get("native_exit") != 0
                or not _stop_stdout_matches(
                    read_ordinary(
                        self.directory / ("stop-" + role + "-stdout.private"),
                        private=True,
                    ), row["Id"]
                )
                or result.get("stdout_sha256")
                != sha256(
                    read_ordinary(
                        self.directory / ("stop-" + role + "-stdout.private"),
                        private=True,
                    )
                )
                or result.get("post_state") != self._stop_state(row)
                or result.get("exit_code") != row["State"]["ExitCode"]
            ):
                fail("SCHEMA_WRITER_STOP_NATIVE_PROOF_INVALID")
            events = result.get("events", [])
            if (
                result.get("event_path") != str(event_path)
                or events != [x for x in persisted_events if x.get("id") == row["Id"]]
                or not ready["ready_at_ns"] <= invocation["issued_at_ns"]
            ):
                fail("SCHEMA_STOP_EVENT_ORIGIN_INVALID")
            actions = [x["action"] for x in events]
            kills = [
                (int(x["signal"]), x["time_ns"])
                for x in events
                if x["action"] == "kill"
            ]
            dies = [x for x in events if x["action"] == "die"]
            expected_kills = [15, 9] if row["State"]["ExitCode"] == 137 else [15]
            if (
                any(
                    x.get("id") != row["Id"]
                    or not invocation["issued_at_ns"]
                    <= x.get("time_ns", 0)
                    <= result["ended_at_ns"] + 10**9
                    for x in events
                )
                or [x[0] for x in kills] != expected_kills
                or len(dies) != 1
                or int(dies[0]["exit_code"]) != row["State"]["ExitCode"]
                or actions.count("stop") != 1
                or any(
                    x in actions
                    for x in ["start", "restart", "oom", "pause", "unpause", "destroy"]
                )
            ):
                fail("SCHEMA_WRITER_STOP_NATIVE_EVENTS_INVALID")
            if row["State"]["ExitCode"] == 137:
                if (
                    not policy
                    or role not in LEGACY_COMMANDS
                    or result.get("kind") != "A60_CONTROLLED_NON_GRACEFUL_TERMINATED"
                    or not result.get("force_proof")
                    or result["force_proof"] != self._daemon_force_proof(
                        row["Id"], invocation["issued_at_ns"], result["ended_at_ns"]
                    )
                    or result["elapsed_ns"] < 59 * 10**9
                    or kills[1][1] - kills[0][1] < 59 * 10**9
                ):
                    fail("SCHEMA_LEGACY_STOP_PROOF_INVALID")
            elif row["State"]["ExitCode"] != 0:
                fail("SCHEMA_WRITER_STOP_UNCONFIRMED")
        if self.stop_events is not None:
            captured = persisted_events + self.stop_events.snapshot()
            migration_events = {canonical_bytes(e): e for e in captured
                                if e["role"] == "app-migrate"}
            if migration_events:
                self._confirm_migration_events(list(migration_events.values()))
            for event in captured:
                if event["action"] in [
                    "start",
                    "restart",
                    "unpause",
                    "pause",
                    "destroy",
                ] and (
                    event["role"] in (*WRITERS, *DATA)
                    or event["role"]
                    not in (
                        *DATA,
                        "frontend",
                        "gateway",
                        "gateway-worker",
                        "guacamole",
                        "app-migrate",  # Only the exact native CID passed the check above.
                    )
                ):
                    fail("SCHEMA_WRITER_RESTART_OR_FOREIGN_EFFECT")
        self.assert_no_activity()
        user = self.values["APP_MYSQL_USER"].replace("'", "''")
        if (
            self.sql(
                "SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE USER='"
                + user
                + "' AND ID<>CONNECTION_ID();"
            ).strip()
            != b"0"
        ):
            fail("SCHEMA_WRITER_CONNECTION_REMAINS")
        receipt = {
            "writers_stopped": True,
            "identities_sha256": sha256(canonical_bytes(baseline["writers"])),
            "operation_id": self.plan.operation_id,
            "intent_sha256": sha256(canonical_bytes(intent)),
            "contract": "POST_TERMINATION_QUIESCENCE_NOT_CONTINUOUS_IDLE",
            "legacy_non_graceful_roles": [
                role
                for role in LEGACY_COMMANDS
                if self.service(role)["State"]["ExitCode"] == 137
            ],
        }
        path = self.directory / 'writer-quiescence-result.json'
        if receipt['legacy_non_graceful_roles']:
            receipt['post_termination_data'] = self.data_digest()
        if path.exists():
            if read_private_json(path) != receipt:
                fail('SCHEMA_QUIESCENCE_EPOCH_CHANGED')
        else:
            atomic_write(path, canonical_bytes(receipt), replace=False)
        return receipt

    def backup(self):
        path = self.directory / "backend.sql"
        receipt = self.directory / "backup-result.json"
        if receipt.exists():
            return self.read_backup()
        if path.exists():
            fail("SCHEMA_BACKUP_UNCONFIRMED")
        args = [
            "exec",
            self.spec["database"]["id"],
            "sh",
            "-eu",
            "-c",
            'MYSQL_PWD="$(cat /run/secrets/app_db_root_password)"; export MYSQL_PWD; exec mysqldump --protocol=TCP --host=127.0.0.1 --user=root --single-transaction --skip-lock-tables --hex-blob --routines --events --triggers --set-gtid-purged=OFF --no-tablespaces --databases "$@"',
            "remoteops-schema-backup",
            self.values["APP_MYSQL_DATABASE"],
        ]
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            self.run(args, timeout=300, stdout=output)
            output.flush()
            os.fsync(output.fileno())
        raw = read_ordinary(path, private=True)
        if (
            len(raw) < 128
            or b"-- Dump completed on " not in raw[-512:]
            or not raw.endswith(b"\n")
        ):
            fail("SCHEMA_BACKUP_INCOMPLETE")
        result = {
            "path": str(path),
            "bytes": len(raw),
            "sha256": sha256(raw),
            "native_exit": 0,
            "database": self.spec["database"],
            "head": self.schema()["head"],
        }
        if result["head"] != self.source_head:
            fail("SCHEMA_BACKUP_HEAD_CHANGED")
        atomic_write(receipt, canonical_bytes(result), mode=0o600, replace=False)
        return result

    def read_backup(self):
        result = read_private_json(self.directory / "backup-result.json")
        raw = read_ordinary(Path(result["path"]), private=True)
        if (
            len(raw) != result["bytes"]
            or sha256(raw) != result["sha256"]
            or result["native_exit"] != 0
            or result["database"] != self.spec["database"]
        ):
            fail("SCHEMA_BACKUP_CHANGED")
        return result

    def migration_object(self):
        name = self.spec["migration_container"]
        try:
            r = self.runner(
                [self.docker, "inspect", name],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired):
            fail("SCHEMA_MIGRATION_OBSERVATION_UNKNOWN")
        if r.returncode:
            return None
        rows = json.loads(r.stdout)
        if len(rows) != 1:
            fail("SCHEMA_MIGRATION_IDENTITY_INVALID")
        row = rows[0]
        labels = row["Config"].get("Labels") or {}
        if (
            row["Image"] != self.spec["target"]["image_id"]
            or labels.get("remoteops.c2.operation") != self.plan.operation_id
            or labels.get("com.docker.compose.project") != self.plan.project
            or labels.get("com.docker.compose.service") != "app-migrate"
            or labels.get("com.docker.compose.project.working_dir")
            != self.plan.version_root
        ):
            fail("SCHEMA_MIGRATION_IDENTITY_INVALID")
        return row

    def _confirm_migration_events(self, events):
        """No role-wide exception: only this issued one-shot's proven epoch."""
        if any(not (self.directory / name).exists() for name in
               ("migration-issued.json", "migration-result.json")):
            fail("SCHEMA_MIGRATION_EVENT_UNISSUED")
        issued = read_private_json(self.directory / "migration-issued.json")
        proof = read_private_json(self.directory / "migration-result.json")
        if (issued.get("operation_id") != self.plan.operation_id
                or issued.get("phase") != "MIGRATION_ISSUED"
                or issued.get("plan_sha256") != sha256(canonical_bytes(self.plan.as_dict()))
                or issued.get("database") != self.spec["database"]
                or issued.get("image_id") != self.spec["target"]["image_id"]
                or issued.get("container_name") != self.spec["migration_container"]
                or issued.get("stop_intent_sha256") != sha256(read_ordinary(
                    self.directory / "writer-stop-intent.json", private=True))
                or issued.get("quiescence_sha256") != sha256(read_ordinary(
                    self.directory / "writer-quiescence-result.json", private=True))
                or issued.get("backup_sha256") != self.read_backup()["sha256"]):
            fail("SCHEMA_MIGRATION_EVENT_INTENT_INVALID")
        row = self.migration_object()
        if (row is None or row.get("RestartCount") != 0
                or row["State"].get("Running") is not False
                or row["State"].get("Status") != "exited"
                or row["State"].get("Pid") != 0
                or row["State"].get("OOMKilled") is not False
                or row["State"].get("ExitCode") != 0
                or proof.get("container_id") != row["Id"]
                or proof.get("image_id") != row["Image"]
                or proof.get("native_exit") != 0
                or proof.get("database") != self.spec["database"]
                or proof.get("started_at") != row["State"].get("StartedAt")
                or proof.get("finished_at") != row["State"].get("FinishedAt")
                or proof.get("output_sha256") != sha256(read_ordinary(
                    self.directory / "migration-output.private", private=True))):
            fail("SCHEMA_MIGRATION_EVENT_IDENTITY_INVALID")
        self._verify_migration_execution(row)
        if (sorted(e["action"] for e in events) != ["die", "start"]
                or any(e["id"] != row["Id"] or not issued["issued_at_ns"]
                       <= e["time_ns"] <= proof["confirmed_at_ns"] for e in events)
                or next(e for e in events if e["action"] == "die").get("exit_code") != "0"):
            fail("SCHEMA_MIGRATION_FOREIGN_OR_REPLAYED_EVENT")

    def _target_rendered(self):
        from .config import SubprocessComposeRenderer

        root = Path(self.plan.version_root)
        raw = read_ordinary(root / "docker-compose.yml", private=True)
        if sha256(raw) != self.spec["target"]["compose_sha256"]:
            fail("SCHEMA_TARGET_COMPOSE_CHANGED")
        values = parse_env(read_ordinary(root / ".env", private=True).decode())
        semantic = dict(values)
        semantic.pop("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", None)
        if sha256(canonical_bytes(semantic)) != self.spec["target"]["semantic_env_sha256"]:
            fail("SCHEMA_TARGET_CONFIG_CHANGED")
        rendered = SubprocessComposeRenderer(self.docker).render_json(
            raw.decode(), values,
            project_directory=str(root))
        return root, rendered

    def confirm_target_roles(self, admission_before):
        """Read the exact desired execution configuration; never recreate it."""
        from .source_material import validate_projected_container

        root, rendered = self._target_rendered()
        manifest = json.loads(read_ordinary(root / "offline-images/MANIFEST.json"))
        images = {item["image"]: item["image_id"] for item in manifest}
        for role in self.plan.services:
            if role == "app-migrate" or role == "proxmox-refresh-worker" and not admission_before:
                continue
            row = self.service(role)
            if (row["State"].get("Running") is not True
                    or row["State"].get("OOMKilled") is not False
                    or row["Image"] != images.get(rendered["services"][role]["image"])):
                fail("SCHEMA_TARGET_ROLE_UNCONFIRMED")
            validate_projected_container(
                row, role=role, project=self.plan.project, root=root,
                config_files=str(root / "docker-compose.yml"), rendered=rendered,
                image=self.inspect(row["Image"]))
        return {"target_roles_verified": True}

    def forward_enable_no_commit(self, approval):
        """Fresh, bounded facts for this explicitly approved one-shot, never enable."""
        original = Path(approval["original_invocation_path"])
        raw = read_ordinary(original, private=True)
        invocation = json.loads(raw)
        if (sha256(raw) != approval["original_invocation_sha256"]
                or original.stat().st_mtime_ns != approval["original_invocation_mtime_ns"]
                or invocation.get("operation_id") != self.plan.operation_id):
            fail("ENABLE_FORWARD_ORIGINAL_INVOCATION_INVALID")
        proc = Path("/proc") / str(invocation["pid"]) / "stat"
        if proc.exists() and proc.read_text().rsplit(")", 1)[1].split()[0] != "Z":
            fail("ENABLE_FORWARD_ORIGINAL_STILL_RUNNING")
        terminal = read_ordinary(Path(approval["original_controller_output"]), private=True)
        if (sha256(terminal) != approval["original_controller_output_sha256"]
                or json.loads(terminal).get("status") != "UNKNOWN"
                or json.loads(terminal).get("operation_id") != self.plan.operation_id):
            fail("ENABLE_FORWARD_ORIGINAL_RETURN_INVALID")
        if (self.directory / "control-native-enable.json").exists() or Path(
            "/var/lib/remote-ops/proxmox-refresh-control/inflight.json"
        ).exists():
            fail("ENABLE_FORWARD_PRIOR_NATIVE_OR_GATE_PRESENT")
        worker = self.service("proxmox-refresh-worker")
        if self._stop_state(worker) != approval["expected_worker"]:
            fail("ENABLE_FORWARD_WORKER_CHANGED")
        root = Path(self.plan.version_root)
        if sha256(read_ordinary(root / ".env", private=True)) != approval["environment_sha256"]:
            fail("ENABLE_FORWARD_ENV_CHANGED")
        from datetime import datetime, timezone
        stamp = datetime.fromtimestamp(original.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        if self.sql(
            "SELECT enabled,(pending_instance_id IS NULL AND pending_generation IS NULL AND pending_owner_hash IS NULL AND pending_binding_revision IS NULL AND pending_binding_hash IS NULL AND pending_deadline IS NULL) FROM proxmox_refresh_control WHERE id=1;"
            "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_mysql_thread_id<>CONNECTION_ID();"
            "SELECT COUNT(*) FROM audit_logs WHERE action='PROXMOX_REFRESH_CONTROL_CHANGED' AND occurred_at>='" + stamp + "';"
        ).decode().splitlines() != ["0\t1", "0", "0"]:
            fail("ENABLE_FORWARD_COMMIT_OR_TRANSACTION_PRESENT")
        migration = self.migration_object()
        if migration is None or migration["Id"] != approval["migration_container_id"]:
            fail("ENABLE_FORWARD_MIGRATION_IDENTITY_CHANGED")
        ids = self.run(["ps", "-aq", "--no-trunc", "--filter",
                        "label=com.docker.compose.project=" + self.plan.project]).decode().split()
        _root, rendered = self._target_rendered()
        for cid in ids:
            row = self.inspect(cid)
            labels = row["Config"].get("Labels") or {}
            role = labels.get("com.docker.compose.service")
            if (role == "app-migrate" and cid != migration["Id"]
                    or role != "app-migrate" and role not in rendered["services"]
                    or role == "admin-cli" and row["State"]["Running"]
                    or labels.get("org.opencontainers.image.created_by") == "remote-ops-proxmox-refresh-control" and row["State"]["Running"]):
                fail("ENABLE_FORWARD_FOREIGN_OR_RUNNING_NATIVE")
        self.assert_objects(approval["data_baseline"])
        self.confirm_target_roles(True)
        return {"current_no_committed_enable": True, "original_return_reconstructed": False}

    def _verify_migration_execution(self, row):
        from .source_material import validate_projected_container

        root, rendered = self._target_rendered()
        rendered["services"]["app-migrate"]["image"] = self.spec["target"]["image_id"]
        validate_projected_container(
            row, role="app-migrate", project=self.plan.project, root=root,
            config_files=str(root / "docker-compose.yml") + "," + str(self.directory / "migration-compose.json"),
            rendered=rendered, image=self.inspect(self.spec["target"]["image_id"]))

    def issue_migration(self):
        if self.migration_object() is not None:
            fail("SCHEMA_MIGRATION_ALREADY_EXISTS")
        root = Path(self.plan.version_root)
        override = self.directory / "migration-compose.json"
        payload = canonical_bytes(
            {"services": {"app-migrate": {"image": self.spec["target"]["image_id"]}}}
        )
        if override.exists():
            if read_ordinary(override, private=True) != payload:
                fail("SCHEMA_MIGRATION_OVERRIDE_CHANGED")
        else:
            atomic_write(override, payload, mode=0o600, replace=False)
        atomic_write(self.directory / "migration-issued.json", canonical_bytes({
            "operation_id": self.plan.operation_id, "phase": "MIGRATION_ISSUED",
            "plan_sha256": sha256(canonical_bytes(self.plan.as_dict())),
            "database": self.spec["database"], "image_id": self.spec["target"]["image_id"],
            "container_name": self.spec["migration_container"],
            "stop_intent_sha256": sha256(read_ordinary(self.directory / "writer-stop-intent.json", private=True)),
            "quiescence_sha256": sha256(read_ordinary(self.directory / "writer-quiescence-result.json", private=True)),
            "backup_sha256": self.read_backup()["sha256"], "issued_at_ns": time.time_ns(),
        }), replace=False)
        self.run(
            [
                "compose",
                "--project-name",
                self.plan.project,
                "--project-directory",
                str(root),
                "--env-file",
                str(root / ".env"),
                "-f",
                str(root / "docker-compose.yml"),
                "-f",
                str(override),
                "run",
                "-d",
                "--no-deps",
                "--pull",
                "never",
                "--name",
                self.spec["migration_container"],
                "--label",
                "remoteops.c2.operation=" + self.plan.operation_id,
                "app-migrate",
            ],
            timeout=60,
        )
        row = self.migration_object()
        if row is None:
            fail("SCHEMA_MIGRATION_ISSUED_UNKNOWN")
        self.run(["wait", row["Id"]], timeout=300)
        return self.confirm_migration()

    def confirm_migration(self):
        row = self.migration_object()
        if (
            row is None
            or row["State"]["Running"]
            or row["State"].get("Status") != "exited"
            or row["State"].get("ExitCode") != 0
        ):
            fail("SCHEMA_MIGRATION_PROOF_UNAVAILABLE")
        output = self.run(["logs", row["Id"]])
        if b"FE012_21_PREFLIGHT=PASS MODE=FORWARD_MIGRATION" not in output:
            fail("SCHEMA_MIGRATION_PROOF_UNAVAILABLE")
        state = self.schema()
        if state["head"] != self.target_head:
            fail("SCHEMA_MIGRATION_POSTCONDITION_INVALID")
        if self.source_head == BACKEND_0024 and (
            self.sql(
                "SELECT COUNT(*) FROM workspace_instances WHERE registration_source_marker IS NOT NULL;"
            ).strip()
            != b"0"
        ):
            fail("SCHEMA_LEGACY_PROVENANCE_CHANGED")
        if self.target_head == BACKEND_0026:
            initial = self.sql(
                "SELECT COUNT(*) FROM resource_onboarding_operations;"
                "SELECT COUNT(*) FROM guacamole_maintenance_fence WHERE scope='GLOBAL' AND holder_operation_id IS NULL AND generation=0 AND phase='IDLE';"
            ).decode().splitlines()
            if initial != ["0", "1"]:
                fail("SCHEMA_ONBOARDING_INITIAL_STATE_INVALID")
        if self.target_head == BACKEND_0027:
            initial=self.sql("SELECT COUNT(*) FROM ldap_identity_states;SELECT COUNT(*) FROM ldap_source_limits;"
                "SELECT COUNT(*) FROM auth_admin_guard WHERE id=1;"
                "SELECT COUNT(*) FROM auth_sessions WHERE ldap_verified_at IS NOT NULL OR ldap_identity_key IS NOT NULL;").decode().splitlines()
            if initial != ['0','0','1','0']:fail('SCHEMA_LDAP_INITIAL_STATE_INVALID')
        atomic_write(self.directory / "migration-output.private", output, mode=0o600)
        receipt = {
            "container_id": row["Id"],
            "image_id": row["Image"],
            "native_exit": 0,
            "started_at": row["State"]["StartedAt"],
            "finished_at": row["State"]["FinishedAt"],
            "output_sha256": sha256(output),
            "schema": state,
            "database": self.spec["database"],
            "confirmed_at_ns": time.time_ns(),
        }
        atomic_write(
            self.directory / "migration-result.json",
            canonical_bytes(receipt),
            mode=0o600,
        )
        return receipt

    def assert_data(self, baseline):
        self.assert_objects(baseline)
        if self.data_digest() != baseline["data"]:
            fail("SCHEMA_EXISTING_DATA_CHANGED")

    def assert_objects(self, baseline):
        for role, identity in baseline["data_objects"].items():
            row = self.service(role)
            if self.identity(row) != identity or row["State"]["Running"] is not True:
                fail("SCHEMA_DATA_IDENTITY_CHANGED")
            if role in baseline.get("data_lifetimes", {}) and (
                self._stop_state(row) != baseline["data_lifetimes"][role]
            ):
                fail("SCHEMA_DATA_RESTARTED_OR_CHANGED")

    def stage_off_worker(self):
        root = Path(self.plan.version_root)
        self.run(
            [
                "compose",
                "--project-name",
                self.plan.project,
                "--project-directory",
                str(root),
                "--env-file",
                str(root / ".env"),
                "-f",
                str(root / "docker-compose.yml"),
                "up",
                "--no-start",
                "--no-deps",
                "--force-recreate",
                "--pull",
                "never",
                "--no-build",
                "proxmox-refresh-worker",
            ],
            timeout=120,
        )
        return self.confirm_off_worker()

    def confirm_off_worker(self):
        row = self.service("proxmox-refresh-worker")
        env = dict(x.split("=", 1) for x in row["Config"]["Env"] if "=" in x)
        target = parse_env(
            read_ordinary(Path(self.plan.version_root) / ".env", private=True).decode()
        )
        capability = target.get("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED")
        labels = row["Config"].get("Labels") or {}
        state = row["State"]
        if (
            row["Image"] != self.spec["target"]["image_id"]
            or capability not in {"true", "false"}
            or env.get("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED") != capability
            or labels.get("org.opencontainers.image.revision")
            != self.plan.source_commit
            or labels.get("com.docker.compose.project.working_dir")
            != self.plan.version_root
            or state.get("Running") is not False
            or state.get("Status") != "created"
            or state.get("Pid") != 0
            or state.get("OOMKilled") is not False
            or state.get("StartedAt") != "0001-01-01T00:00:00Z"
            or row.get("RestartCount") != 0
        ):
            fail("SCHEMA_OFF_WORKER_UNCONFIRMED")
        off = self.sql(
            "SELECT enabled, ((owner_hash IS NULL AND claim_until IS NULL) OR "
            "(owner_hash IS NOT NULL AND claim_until<=UTC_TIMESTAMP(6))), "
            "(pending_instance_id IS NULL AND pending_generation IS NULL AND "
            "pending_owner_hash IS NULL AND pending_binding_revision IS NULL AND "
            "pending_binding_hash IS NULL AND pending_deadline IS NULL) "
            "FROM proxmox_refresh_control WHERE id=1;"
        )
        if off.strip() != b"0\t1\t1":
            fail("SCHEMA_OFF_CONTROL_UNCONFIRMED")
        return {"id": row["Id"], "image_id": row["Image"], "running": False}

    def restore_source_writers(self, baseline):
        for role in WRITERS:
            if role == "proxmox-refresh-worker":
                continue
            row = self.service(role)
            if self.identity(row) != baseline["writers"][role]:
                fail("SCHEMA_SOURCE_WRITER_IDENTITY_CHANGED")
            if not row["State"]["Running"]:
                self.run(["start", row["Id"]])
        return {
            "source_writer_ids": {
                r: baseline["writers"][r]["id"]
                for r in WRITERS
                if r != "proxmox-refresh-worker"
            }
        }

    def confirm_source_writers(self, baseline):
        for role in WRITERS:
            if role == "proxmox-refresh-worker":
                continue
            row = self.service(role)
            if (
                self.identity(row) != baseline["writers"][role]
                or row["State"]["Running"] is not True
            ):
                fail("SCHEMA_SOURCE_WRITERS_NOT_RESTORED")
        return {
            "source_writer_ids": {
                r: baseline["writers"][r]["id"]
                for r in WRITERS
                if r != "proxmox-refresh-worker"
            }
        }
