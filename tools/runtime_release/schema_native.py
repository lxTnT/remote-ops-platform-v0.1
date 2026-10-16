"""Native facts for the finite C2 Backend 0024 -> 0025 deployment transition.

No application imports: before migration the source image/schema remains the
only authority. Secret expansion is confined to the exact database container.
"""

from __future__ import annotations
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .core import (
    ReleaseError,
    atomic_write,
    canonical_bytes,
    read_ordinary,
    read_private_json,
    sha256,
)
from .config import parse_env

SOURCE_HEAD = "20261003_0024"
TARGET_HEAD = "20261016_0025"
WRITERS = ("api", "sync-worker", "revoke-worker", "proxmox-refresh-worker")
DATA = ("app-mysql", "gateway-db", "guac-db", "guacd")


def fail(code):
    raise ReleaseError(code)


class NativeSchemaTransition:
    def __init__(self, plan, directory: Path, *, docker="docker", runner=None):
        self.plan = plan
        self.spec = plan.metadata["schema_transition"]
        self.directory = Path(directory)
        self.docker = docker
        self.runner = runner or subprocess.run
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
        if rows[0] == SOURCE_HEAD and len(rows) == 1:
            return {"head": SOURCE_HEAD, "marker": None}
        if rows == [TARGET_HEAD, "varchar(36)\tYES\t<NULL>"]:
            return {"head": TARGET_HEAD, "marker": "nullable-varchar36-default-null"}
        fail("SCHEMA_STATE_UNEXPECTED")

    def assert_no_activity(self):
        queries = [
            "SELECT COUNT(*) FROM workspace_lease_slots",
            "SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL",
            "SELECT COUNT(*) FROM guacamole_launch_intents WHERE BINARY status IN ('PENDING','CONNECTED')",
            "SELECT COUNT(*) FROM guacamole_launch_claims WHERE BINARY state IN ('COMMITTED','CONSUMED')",
            "SELECT COUNT(*) FROM sync_runs WHERE BINARY status='RUNNING'",
            "SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE BINARY status IN ('READY','IN_FLIGHT','RETRYABLE')",
            "SELECT COUNT(*) FROM file_transfer_outbox WHERE BINARY status IN ('READY','IN_FLIGHT','RETRYABLE')",
            "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_mysql_thread_id<>CONNECTION_ID()",
        ]
        # Schema-specific queue names/columns are fixed in this source, never supplied by a caller.
        raw = self.sql(";".join(queries) + ";").decode().splitlines()
        if raw != ["0"] * len(queries):
            fail("SCHEMA_WRITER_ACTIVITY_PRESENT")

    def data_digest(self):
        """Stream deterministic existing columns; no row values are stored/logged."""
        rows = (
            self.sql(
                "SELECT TABLE_NAME,COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME<>'alembic_version' AND NOT (TABLE_NAME='workspace_instances' AND COLUMN_NAME='registration_source_marker') ORDER BY TABLE_NAME,ORDINAL_POSITION;"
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

    def stop_writers(self, baseline):
        for role in WRITERS:
            row = self.service(role)
            if self.identity(row) != baseline["writers"][role]:
                fail("SCHEMA_WRITER_IDENTITY_CHANGED")
            if row["State"]["Running"]:
                self.run(["stop", "--time", "60", row["Id"]], timeout=75)
        return self.confirm_stopped(baseline)

    def confirm_stopped(self, baseline):
        for role in WRITERS:
            row = self.service(role)
            if (
                self.identity(row) != baseline["writers"][role]
                or row["State"]["Running"]
                or row["State"].get("ExitCode") != 0
            ):
                fail("SCHEMA_WRITER_STOP_UNCONFIRMED")
        self.assert_no_activity()
        return {
            "writers_stopped": True,
            "identities_sha256": sha256(canonical_bytes(baseline["writers"])),
        }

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
        if result["head"] != SOURCE_HEAD:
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
        if state["head"] != TARGET_HEAD:
            fail("SCHEMA_MIGRATION_POSTCONDITION_INVALID")
        if (
            self.sql(
                "SELECT COUNT(*) FROM workspace_instances WHERE registration_source_marker IS NOT NULL;"
            ).strip()
            != b"0"
        ):
            fail("SCHEMA_LEGACY_PROVENANCE_CHANGED")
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
