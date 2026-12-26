"""Native facts for the finite C2 Backend 0024 -> 0025 deployment transition.

No application imports: before migration the source image/schema remains the
only authority. Secret expansion is confined to the exact database container.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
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
from .config import HOSPITAL_ACCESS_KEY, HOSPITAL_ACCESS_ROLE_KEYS, STOCK_GUACD_IMAGE, parse_env
from .schema_versions import (
    BACKEND_0024, BACKEND_0025, BACKEND_0026, BACKEND_0027, BACKEND_0029,
    BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041, spec_schema_pair,
)

SOURCE_HEAD = "20261003_0024"
TARGET_HEAD = "20261016_0025"
WRITERS = ("api", "sync-worker", "revoke-worker", "proxmox-refresh-worker")
FE010_WRITERS = ("guacamole", "gateway", "gateway-worker", *WRITERS)
DATA = ("app-mysql", "gateway-db", "guac-db", "guacd")
FE010_BACKEND_HEAD = "20261121_0028"
FE010_GATEWAY_SOURCE = "0003_fe01221_event_contract"
FE010_GATEWAY_HEAD = "0004_fe010_collaboration"
HOSPITAL_ACCESS_TABLES = ("access_groups", "access_group_memberships", "hospital_access_grants")
def network_tables() -> dict[str, dict[str, str]]:
    return {
        "vm_asset_networks": {
            "instance_id": "binary(16)", "mode": "varchar(8)", "revision": "int",
            "node": "varchar(128)", "vm_id": "int", "connection_id": "varchar(255)",
            "vm_uuid": "binary(16)?", "mac": "varchar(17)?", "subnet": "varchar(18)?",
            "ipv4": "varchar(15)?", "observed_at": "datetime(6)?", "agent_enabled": "tinyint(1)?",
            "reason": "varchar(40)?", "failures": "int", "retry_at": "datetime(6)?",
            "cooldown_until": "datetime(6)?", "reservation": "binary(16)?",
            "recovery_start": "binary(16)?",
        },
        "vm_network_waits": {
            "request_id": "binary(16)", "instance_id": "binary(16)", "first_instance_id": "binary(16)",
            "started_at": "datetime(6)?", "due_at": "datetime(6)", "reason": "varchar(40)?",
            "address_seen": "tinyint(1)", "budget_seconds": "int",
            "cold": "tinyint(1)", "finished": "tinyint(1)",
        },
    }


def capacity_tables() -> dict[str, dict[str, str]]:
    return {
        "vm_capacity_nodes": {
            "node": "varchar(128)",
            "revision": "int",
            "policy": "json",
            "observation": "json",
            "sampled_at": "datetime(6)?",
            "dispatch": "json",
        },
        "vm_capacity_samples": {
            "node": "varchar(128)",
            "bucket_at": "datetime(6)",
            "metrics": "json",
        },
        "vm_power_enrollments": {
            "instance_id": "binary(16)",
            "mode": "varchar(16)",
            "target_digest": "varchar(64)",
            "environment_id": "binary(16)",
            "confirmed_at": "datetime(6)",
            "exclusive": "tinyint(1)",
        },
    }


def power_schema_definition() -> tuple[
    dict[str, dict[str, str]], dict[str, dict[str, tuple[str, ...]]], dict[str, dict[str, str]]
]:
    # A trailing '?' denotes a nullable column. All four tables start empty.
    columns = {
        "vm_power_policy": {"id": "int", "revision": "int", "idle_minutes": "int"},
        "vm_power_controls": {
            "instance_id": "binary(16)",
            "enabled": "tinyint(1)",
            "revision": "int",
            "node": "varchar(128)",
            "vm_id": "int",
            "connection_id": "varchar(255)",
            "target_digest": "varchar(64)",
            "scope_environment_id": "binary(16)?",
            "capability_observed_at": "datetime(6)",
            "phase": "varchar(16)",
            "idle_due_at": "datetime(6)?",
            "wake_request_id": "binary(16)?",
            "operation_id": "binary(16)?",
            "last_error": "varchar(64)?",
        },
        "vm_power_operations": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "node": "varchar(128)",
            "vm_id": "int",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "issued_at": "datetime(6)",
            "completed_at": "datetime(6)?",
            "task_upid": "varchar(255)?",
            "error": "varchar(64)?",
        },
        "workspace_wake_requests": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "environment_id": "binary(16)",
            "duration_minutes": "int",
            "reason": "varchar(500)",
            "ticket_no": "varchar(128)?",
            "deadline_at": "datetime(6)",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_power_controls": {"ix_vm_power_due": ("phase", "idle_due_at")},
        "vm_power_operations": {"ix_vm_power_node_running": ("node", "action", "state")},
    }
    parents = {
        "vm_power_controls": {"instance_id": "workspace_instances"},
        "vm_power_operations": {"instance_id": "workspace_instances"},
        "workspace_wake_requests": {
            "id": "workspace_lease_acquisitions",
            "instance_id": "workspace_instances",
            "environment_id": "remote_environments",
        },
    }
    return columns, indexes, parents


def snapshot_schema_definition() -> tuple[
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
]:
    columns = {
        "vm_snapshot_capabilities": {
            "instance_id": "binary(16)",
            "target_digest": "varchar(64)",
            "observed_at": "datetime(6)",
            "error_code": "varchar(64)?",
        },
        "vm_snapshot_operations": {
            "id": "binary(16)",
            "snapshot_id": "binary(16)",
            "instance_id": "binary(16)",
            "active_instance_id": "binary(16)?",
            "environment_id": "binary(16)",
            "actor_id": "binary(16)",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "purpose": "varchar(200)",
            "task_upid": "varchar(255)?",
            "original_running": "tinyint(1)?",
            "pve_snapshot_time": "bigint?",
            "error_code": "varchar(64)?",
            "created_at": "datetime(6)",
            "updated_at": "datetime(6)",
            "finished_at": "datetime(6)?",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"ix_vm_snapshot_asset_time": ("instance_id", "created_at")}
    }
    parents = {
        "vm_snapshot_capabilities": {"instance_id": "workspace_instances"},
        "vm_snapshot_operations": {"instance_id": "workspace_instances", "actor_id": "users"},
    }
    uniques: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"uq_vm_snapshot_active_asset": ("active_instance_id",)}
    }
    return columns, indexes, parents, uniques


_SNAPSHOT_TABLE_SQL = "'vm_snapshot_capabilities','vm_snapshot_operations'"
_POWER_TABLE_SQL = "'vm_power_policy','vm_power_controls','vm_power_operations','workspace_wake_requests'"
_CAPACITY_TABLE_SQL = ",".join(f"'{name}'" for name in capacity_tables())
_SETTINGS_TABLE_SQL = "'workspace_duration_policy','feishu_sync_schedule','browser_certificate_observations'"
_HOSPITAL_ACCESS_TABLE_SQL = ",".join(f"'{table}'" for table in HOSPITAL_ACCESS_TABLES)
_HOSPITAL_ACCESS_BASELINE_GROUP = uuid.uuid5(uuid.NAMESPACE_URL, "urn:remote-ops:legacy-hospital-access:v1")
_HOSPITAL_ACCESS_BASELINE_NAME_KEY = sha256("迁移前运维访问范围".encode())
LEGACY_SOURCE = "a60e446f5d46bad32cf2c326b1da2c3d42fab8c6"
LEGACY_API_IMAGE = "sha256:54492cd6d30583925d3170004602d73ab2e727255ee82edd4a1e358acc9a8257"
LEGACY_COMMANDS = {
    "sync-worker": ["python", "-m", "app.tasks.feishu_sync_scheduler"],
    "revoke-worker": ["remote-ops-guacamole-revoke-worker"],
}
PAIRED_INTERRUPT_WORKERS = {
    "gateway-worker": (
        ["/usr/local/bin/remote-ops-gateway-entrypoint"],
        ["python", "-m", "app.worker"],
    ),
    "sync-worker": (
        ["/usr/local/bin/remote-ops-app-entrypoint"],
        ["python", "-m", "app.tasks.feishu_sync_scheduler"],
    ),
    "revoke-worker": (
        ["/usr/local/bin/remote-ops-app-entrypoint"],
        ["remote-ops-guacamole-revoke-worker"],
    ),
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


def _v1_event_text(value, maximum):
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and value == value.strip(" \t")
        and not any(ord(char) < 0x20 for char in value)
    )


def _dormant_v1_pair(raw):
    """Recognize one immutable rejected CONNECT and its unattempted dependent."""
    return _v1_pair(raw, committed=False)


def _v1_pair(raw, *, committed):
    """Validate both canonical payloads, including the actual predecessor key."""
    try:
        rows = [json.loads(bytes.fromhex(line.decode("ascii"))) for line in raw.splitlines()]
        if len(rows) != 2 or not all(isinstance(row, dict) for row in rows):
            return None
        by_type = {row["event_type"]: row for row in rows}
        first, second = by_type["connect"], by_type["disconnect"]
        if committed:
            if (
                first["status"] != "DELIVERED" or first["attempts"] != 1
                or first["predecessor"] is not None or first["delivered_idle"] != 1
                or any(first[k] is not None for k in ("error_class", "error_code", "http_status"))
                or second["status"] != "DEAD_LETTER" or second["attempts"] != 1
                or second["error_class"] != "CONTROL_API_UNAVAILABLE"
                or second["error_code"] != "CONTROL_API_UNAVAILABLE"
                or second["http_status"] is not None or second["no_delivery_or_worker"] != 1
                or second["predecessor"] != first["event_key"]
            ):
                return None
        elif (
            first["status"] != "DEAD_LETTER" or first["attempts"] != 1
            or first["error_class"] != "REMOTE_EVENT_UNAUTHORIZED"
            or first["error_code"] != "REMOTE_EVENT_UNAUTHORIZED"
            or first["http_status"] not in (None, 401, 403)
            or first["predecessor"] is not None
            or second["status"] != "READY" or second["attempts"] != 0
            or any(second[key] is not None for key in ("error_class", "error_code", "http_status"))
            or second["predecessor"] != first["event_key"]
            or any(row["no_delivery_or_worker"] != 1 for row in rows)
        ):
            return None

        bodies = []
        times = []
        for row in (first, second):
            event_id = str(uuid.UUID(row["event_id"]))
            lease_id = str(uuid.UUID(row["lease_id"]))
            if any(re.fullmatch(r"[0-9a-f]{64}", row[key]) is None
                   for key in ("ticket_digest", "browser_digest", "body_sha256")):
                return None
            if not all(_v1_event_text(row[key], 255)
                       for key in ("launch_reference", "session_id")):
                return None
            if row["event_key"] != (
                f'{row["event_type"]}|{lease_id}|{row["launch_reference"]}|{row["session_id"]}'
            ):
                return None
            body = json.loads(row["body"])
            connection = body["connection_id"]
            if not _v1_event_text(connection, 255):
                return None
            expected = {
                "canonicalization_version": "v1", "event_type": row["event_type"].upper(),
                "event_id": event_id, "lease_id": lease_id, "connection_id": connection,
                "launch_reference": row["launch_reference"], "guacamole_session_id": row["session_id"],
                "ticket_digest": row["ticket_digest"], "browser_session_digest": row["browser_digest"],
            }
            if row is second:
                reason = body["disconnect_reason"]
                if reason is not None and not _v1_event_text(reason, 64):
                    return None
                expected["disconnect_reason"] = reason
            canonical = json.dumps(expected, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if row["body"] != canonical or sha256(canonical.encode("utf-8")) != row["body_sha256"]:
                return None
            bodies.append(expected)
            stamp = datetime.fromisoformat(row["created_at"])
            if stamp.tzinfo != timezone.utc:
                return None
            times.append(stamp)
        if times[0] > times[1] or bodies[0]["event_id"] == bodies[1]["event_id"]:
            return None
        if any(bodies[0][key] != bodies[1][key] for key in (
            "lease_id", "connection_id", "launch_reference", "guacamole_session_id",
            "ticket_digest", "browser_session_digest",
        )):
            return None
        return bodies[0], bodies[1], times[1]
    except (KeyError, TypeError, ValueError, AttributeError, UnicodeError):
        return None


def _rejected_transfer(row):
    """Only an authenticated START which the application explicitly did not admit."""
    body = json.loads(row["body"])
    if not isinstance(body, dict) or set(body) != {
        "byte_count", "direction", "extension", "file_name_digest", "guacamole_session_id",
        "launch_reference", "lease_id", "reason_code", "status", "transfer_id",
    }:
        return False
    denied = "COLLABORATION_TRANSFER_START_REJECTED"
    return (
        row["event_type"] == "transfer" and row["status"] == "DEAD_LETTER"
        and row["error_class"] == row["error_code"] == denied and row["attempts"] == 1
        and row["http_status"] in (None, 409) and row["predecessor"] is None
        and row["no_delivery_or_worker"] == 1
        and row["body"] == json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        and sha256(row["body"].encode()) == row["body_sha256"]
        and all(re.fullmatch(r"[0-9a-f]{64}", value) for value in (
            row["ticket_digest"], row["browser_digest"], body["file_name_digest"]))
        and _v1_event_text(row["launch_reference"], 255)
        and row["launch_reference"] == body["launch_reference"]
        and str(uuid.UUID(row["lease_id"])) == body["lease_id"]
        and str(uuid.UUID(row["session_id"])) == row["session_id"] == body["guacamole_session_id"]
        and body["direction"] in ("UPLOAD", "DOWNLOAD")
        and body["status"] == "STARTED" and body["reason_code"] == "TRANSFER_STARTED"
        and type(body["byte_count"]) is int and body["byte_count"] == 0
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}", body["extension"])
        and re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", body["transfer_id"])
        and row["event_key"] == f"transfer-v2|{row['session_id']}|{body['transfer_id']}|STARTED"
    )


def _historical_groups(raw, count):
    """Partition the whole sample, never a subset. Unknown or incomplete chains block."""
    try:
        pairs, transfers, ids, keys, transfer_ids = {}, [], set(), set(), set()
        lines = raw.splitlines()
        if not 1 <= count <= 64 or len(lines) != count:
            return None
        now = datetime.now(timezone.utc)
        for line in lines:
            row = json.loads(bytes.fromhex(line.decode("ascii")))
            stamp = datetime.fromisoformat(row["created_at"])
            if stamp.tzinfo != timezone.utc or stamp >= now:
                return None
            event_id = uuid.UUID(row["event_id"])
            if event_id in ids or row["event_key"] in keys:
                return None
            ids.add(event_id)
            keys.add(row["event_key"])
            if row["event_type"] == "transfer":
                if not _rejected_transfer(row):
                    return None
                transfer_id = json.loads(row["body"])["transfer_id"]
                if transfer_id in transfer_ids:
                    return None
                transfer_ids.add(transfer_id)
                transfers.append(row)
            elif row["event_type"] in ("connect", "disconnect"):
                pairs.setdefault(row["session_id"], []).append(line)
            else:
                return None
        proofs, disconnects = [], []
        for group in pairs.values():
            if len(group) == 1:
                item = json.loads(bytes.fromhex(group[0].decode("ascii")))
                if (
                    item["event_type"] != "disconnect" or item["status"] != "DEAD_LETTER"
                    or item["error_code"] != "CONTROL_API_UNAVAILABLE"
                    or not _v1_event_text(item["predecessor"], 1024)
                    or item["predecessor"] in keys
                ):
                    return None
                disconnects.append((item["predecessor"], group[0]))
            else:
                proofs.append(_dormant_v1_pair(b"\n".join(group)))
        if any(p is None for p in proofs) or any(r["session_id"] in pairs for r in transfers):
            return None
        return proofs, transfers, disconnects
    except (KeyError, TypeError, ValueError, AttributeError, UnicodeError):
        return None



def _utf8_sql_literal(value):
    # Metadata comes from database rows, never interpolate it as SQL syntax.
    return "X'" + value.encode("utf-8").hex() + "'"


def _tcp_rows(raw):
    lines = raw.splitlines()
    header = lines[0].split() if lines else []
    if header[:4] not in (["sl", "local_address", "rem_address", "st"],
                          ["sl", "local_address", "remote_address", "st"]):
        return None
    rows = [line.split() for line in lines[1:]]
    return rows if all(len(row) >= 4 for row in rows) else None


def _tcp_table_idle(raw):
    rows = _tcp_rows(raw)
    # LISTEN and TIME_WAIT do not have an application-owned peer.
    return rows is not None and all(row[3].upper() in {"0A", "06"} for row in rows)


def _proc_tcp_tables(pid):
    """Read only the exact container network namespace."""
    if type(pid) is not int or pid <= 1:
        return None
    root = Path("/proc") / str(pid) / "net"
    ns_file = root.parent / "ns/net"
    before = ns_file.readlink()
    if before == Path("/proc/self/ns/net").readlink():
        return None
    tables = tuple((root / family).read_text(encoding="ascii") for family in ("tcp", "tcp6"))
    return (before, tables) if ns_file.readlink() == before else None


def _proc_no_tcp_connections(pid):
    view = _proc_tcp_tables(pid)
    return view is not None and all(_tcp_table_idle(table) for table in view[1])


def _tcp_address(value):
    packed, port = value.split(":")
    if not re.fullmatch(r"(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{32})", packed) or not re.fullmatch(
        r"[0-9a-fA-F]{4}", port
    ):
        raise ValueError("Invalid TCP address")
    # Linux presents each 32-bit address word in native byte order.
    address = ipaddress.ip_address(b"".join(
        int(packed[index:index + 8], 16).to_bytes(4, sys.byteorder)
        for index in range(0, len(packed), 8)
    ))
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address, int(port, 16)


def _established_tcp_peers(tables, *, only_idle_or_established):
    peers = set()
    for table in tables:
        rows = _tcp_rows(table)
        if rows is None:
            return None
        for row in rows:
            state = row[3].upper()
            if state == "01":
                peers.add((_tcp_address(row[1]), _tcp_address(row[2])))
            elif only_idle_or_established and state not in {"0A", "06"}:
                return None
    return peers


def _network_attachments(row):
    return row.get("NetworkSettings", {}).get("Networks", {})


def _guacamole_db_routes(guacamole, guac_db):
    routes = set()
    database_networks = _network_attachments(guac_db)
    for name, client in _network_attachments(guacamole).items():
        database = database_networks.get(name, {})
        if not client.get("NetworkID") or client["NetworkID"] != database.get("NetworkID"):
            continue
        for field in ("IPAddress", "GlobalIPv6Address"):
            if client.get(field) and database.get(field):
                routes.add((ipaddress.ip_address(client[field]), ipaddress.ip_address(database[field])))
    return routes


def _proc_guacamole_idle_except_jdbc(guacamole, guac_db):
    client_view = _proc_tcp_tables(guacamole["State"]["Pid"])
    database_view = _proc_tcp_tables(guac_db["State"]["Pid"])
    if client_view is None or database_view is None or client_view[0] == database_view[0]:
        return False
    peers = _established_tcp_peers(client_view[1], only_idle_or_established=True)
    mirrored = _established_tcp_peers(database_view[1], only_idle_or_established=False)
    if peers is None or mirrored is None:
        return False
    routes = _guacamole_db_routes(guacamole, guac_db)
    return all(
        local[0] != remote[0] and (local[0], remote[0]) in routes
        and local[1] > 1023 and local[1] != 3306 and remote[1] == 3306
        and (remote, local) in mirrored
        for local, remote in peers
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


def guacd_retag_labels(provenance, image_id):
    from .material import GUACD_UPSTREAM

    if (
        not isinstance(provenance, dict)
        or set(provenance) != {
            "baseline_reference", "baseline_image_id", "baseline_original_revision", "patch_sha256",
        }
        or provenance["baseline_reference"] != STOCK_GUACD_IMAGE
        or provenance["baseline_original_revision"] != GUACD_UPSTREAM
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(provenance["baseline_image_id"]))
        or provenance["baseline_image_id"] == image_id
        or not re.fullmatch(r"[0-9a-f]{64}", str(provenance["patch_sha256"]))
    ):
        fail("SCHEMA_GUACD_MATERIAL_MISMATCH")
    return {
        "org.opencontainers.image.revision": provenance["baseline_original_revision"],
        "org.remoteops.guacd.base-image-id": provenance["baseline_image_id"],
        "org.remoteops.guacd.shared-drive.patch-sha256": provenance["patch_sha256"],
    }


class NativeSchemaTransition:
    database_role = "app-mysql"
    database_name_key = "APP_MYSQL_DATABASE"
    database_user_key = "APP_MYSQL_USER"
    root_password_file = "/run/secrets/app_db_root_password"
    backup_file = "backend.sql"
    migration_role = "app-migrate"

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

    @property
    def writers(self):
        return FE010_WRITERS if self.paired else WRITERS

    @property
    def paired(self):
        return getattr(self, "spec", {}).get("version") == 2

    @property
    def retained_rollback(self):
        return getattr(self, "spec", {}).get("mode") == "retained_rollback"

    @property
    def retains_gateway_schema(self):
        return getattr(self, "spec", {}).get("mode") in {"retained_rollback", "app_upgrade"}

    @property
    def quiescence_directory(self):
        return self.directory

    def gateway(self):
        if self.spec.get("version") != 2:
            fail("SCHEMA_GATEWAY_TRANSITION_NOT_BOUND")
        return NativeGatewaySchemaTransition(self)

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
            or labels.get("com.docker.compose.service") != self.database_role
        ):
            fail("SCHEMA_DATABASE_IDENTITY_CHANGED")
        return [
            "exec",
            cid,
            "sh",
            "-eu",
            "-c",
            f'MYSQL_PWD="$(cat {self.root_password_file})"; export MYSQL_PWD; exec mysql --protocol=TCP --host=127.0.0.1 --user=root --batch --skip-column-names "$@"',
            "remoteops-schema-read",
            "--connect-timeout=5",
            "--database=" + self.values[self.database_name_key],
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
        if rows[0] in {
            BACKEND_0025, BACKEND_0026, BACKEND_0027, FE010_BACKEND_HEAD,
            BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041,
        } and rows[1:] == ["varchar(36)\tYES\t<NULL>"]:
            if rows[0] != BACKEND_0025:
                self._validate_onboarding_schema(rows[0])
            if rows[0] in {BACKEND_0027, FE010_BACKEND_HEAD, BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_ldap_schema(revision=rows[0])
            if rows[0] in {FE010_BACKEND_HEAD, BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_fe010_layout(
                    ("workspace_collaborations", "collaboration_pairing_codes",
                     "collaboration_recipient_confirmations", "collaboration_operations"),
                    (("workspace_instances", "collaboration_enabled"),
                     ("guacamole_launch_intents", "collaboration_tracking")),
                )
            if rows[0] in {BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_asset_lists_layout()
            if rows[0] in {BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_hospital_access_layout(named_rules=rows[0] in {BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041})
            elif rows[0] == BACKEND_0029 and getattr(self, "target_head", None) == BACKEND_0030:
                existing = self.sql(
                    "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN (" + _HOSPITAL_ACCESS_TABLE_SQL + ");"
                ).strip()
                if existing != b"0":
                    fail("SCHEMA_HOSPITAL_ACCESS_SOURCE_LAYOUT_CHANGED")
            if rows[0] in {BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_settings_layout()
            if rows[0] in {BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_power_layout()
            if rows[0] in {BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_power_preferences()
            if rows[0] in {BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_snapshot_layout()
            if rows[0] in {BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_snapshot_scope()
            if rows[0] in {BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_lease_allocations()
            if rows[0] in {BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                self._validate_access_info()
            if rows[0] in {BACKEND_0040, BACKEND_0041}:
                self._validate_capacity_layout()
            elif rows[0] == BACKEND_0039 and getattr(self, "target_head", None) == BACKEND_0040:
                partial = self.sql(
                    "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN ('vm_capacity_nodes','vm_capacity_samples','vm_power_enrollments');"
                )
                if partial.strip() != b"0":
                    fail("SCHEMA_CAPACITY_SOURCE_LAYOUT_CHANGED")
            if rows[0] == BACKEND_0041:
                self._validate_vm_tables(network_tables(), {}, {}, {}, "'vm_asset_networks','vm_network_waits'",
                                         "VM_NETWORK_SCHEMA_INVALID", primary_keys={"vm_network_waits": ("request_id",)})
            elif rows[0] == BACKEND_0040 and getattr(self, "target_head", None) == BACKEND_0041:
                if self.sql("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                            "AND TABLE_NAME IN ('vm_asset_networks','vm_network_waits');").strip() != b"0":
                    fail("SCHEMA_NETWORK_SOURCE_LAYOUT_CHANGED")
            if rows[0] == BACKEND_0036 and getattr(self, "target_head", None) == BACKEND_0037:
                partial = self.sql(
                    "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME='hospital_grant_rules';"
                )
                if partial.strip() != b"0":
                    fail("SCHEMA_GRANT_RULE_SOURCE_LAYOUT_CHANGED")
            return {"head": rows[0], "marker": "nullable-varchar36-default-null"}
        fail("SCHEMA_STATE_UNEXPECTED")

    def _validate_capacity_layout(self):
        self._validate_vm_tables(
            capacity_tables(), {}, {}, {}, _CAPACITY_TABLE_SQL, "VM_CAPACITY_SCHEMA_INVALID",
            primary_keys={"vm_capacity_samples": ("node", "bucket_at")},
        )

    def _validate_power_preferences(self):
        rows = self.sql(
            "SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>') "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND "
            "((TABLE_NAME='workspace_instances' AND COLUMN_NAME IN ('vm_power_enabled','vm_power_revision')) OR "
            "(TABLE_NAME='resource_onboarding_operations' AND COLUMN_NAME='vm_power_enabled')) "
            "ORDER BY TABLE_NAME,COLUMN_NAME;"
        ).decode().splitlines()
        if rows != [
            "resource_onboarding_operations\tvm_power_enabled\ttinyint(1)\tNO\t1",
            "workspace_instances\tvm_power_enabled\ttinyint(1)\tNO\t1",
            "workspace_instances\tvm_power_revision\tint\tNO\t0",
        ]:
            fail("SCHEMA_POWER_PREFERENCE_LAYOUT_INVALID")

    def _validate_lease_allocations(self):
        rows = self.sql(
            "SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>'),IF(EXTRA='', '-', EXTRA) "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
            "AND TABLE_NAME='workspace_leases' "
            "AND COLUMN_NAME IN ('allocated_proxmox_vm_id','allocated_vm_name') "
            "ORDER BY COLUMN_NAME;"
        ).decode().splitlines()
        if rows != [
            "allocated_proxmox_vm_id\tint\tYES\t<NULL>\t-",
            "allocated_vm_name\tvarchar(255)\tYES\t<NULL>\t-",
        ]:
            fail("SCHEMA_LEASE_ALLOCATION_LAYOUT_INVALID")

    def _validate_access_info(self):
        rows = self.sql(
            "SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>'),IF(EXTRA='', '-', EXTRA) "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
            "AND TABLE_NAME='remote_environments' "
            "AND COLUMN_NAME IN ('access_bastion_url','access_vpn_entry','bastion_name') "
            "ORDER BY COLUMN_NAME;"
        ).decode().splitlines()
        if rows != [
            "access_bastion_url\tvarchar(2048)\tYES\t<NULL>\t-",
            "access_vpn_entry\tvarchar(512)\tYES\t<NULL>\t-",
            "bastion_name\tvarchar(128)\tYES\t<NULL>\t-",
        ]:
            fail("SCHEMA_ACCESS_INFO_LAYOUT_INVALID")

    def _validate_power_layout(self):
        columns, indexed, parents = power_schema_definition()
        self._validate_vm_tables(columns, indexed, parents, {}, _POWER_TABLE_SQL, "VM_POWER_SCHEMA_INVALID")

    def _validate_snapshot_scope(self):
        table = "vm_snapshot_scope_bindings"
        self._validate_vm_tables(
            {table: {"operation_id": "binary(16)", "scope_fingerprint": "varchar(64)"}},
            {}, {table: {"operation_id": "vm_snapshot_operations"}}, {}, "'" + table + "'",
            "VM_SNAPSHOT_SCOPE_SCHEMA_INVALID",
        )

    def _validate_snapshot_layout(self):
        columns, indexed, parents, uniques = snapshot_schema_definition()
        self._validate_vm_tables(columns, indexed, parents, uniques, _SNAPSHOT_TABLE_SQL, "VM_SNAPSHOT_SCHEMA_INVALID")

    def _validate_vm_tables(self, columns, indexed, parents, uniques, table_names, error, *, primary_keys=None):
        table_filter = "TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + table_names + ")"

        def rows(query):
            return [line.split("\t") for line in self.sql(query).decode().splitlines()]

        tables = rows("SELECT TABLE_NAME FROM information_schema.TABLES WHERE " + table_filter
                      + " AND ENGINE='InnoDB' AND TABLE_COLLATION LIKE 'utf8mb4%';")
        if sorted(row[0] for row in tables) != sorted(columns):
            fail(error)
        observed = rows(
            "SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>') "
            "FROM information_schema.COLUMNS WHERE " + table_filter + ";"
        )
        expected = [
            [table, name, kind.rstrip("?"), "YES" if kind.endswith("?") else "NO", "<NULL>"]
            for table, fields in columns.items() for name, kind in fields.items()
        ]
        if sorted(observed) != sorted(expected):
            fail(error)
        if primary_keys and self.sql(
            "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE " + table_filter + " AND EXTRA<>'';"
        ).strip() != b"0":
            fail(error)
        indexes = {}
        for table, name, unique, seq, field, prefix in rows(
            "SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,COALESCE(SUB_PART,'') "
            "FROM information_schema.STATISTICS WHERE " + table_filter
            + " ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX;"
        ):
            if primary_keys and name != "PRIMARY":
                fail(error)
            if name != "PRIMARY" and unique == "0" and name not in uniques.get(table, {}):
                fail(error)
            indexes.setdefault((table, name), []).append((field, prefix, int(seq), unique))
        for table, fields in columns.items():
            keys = (primary_keys or {}).get(table, (next(iter(fields)),))
            if indexes.get((table, "PRIMARY")) != [(col, "", i, "0") for i, col in enumerate(keys, 1)]:
                fail(error)
            for name, names in uniques.get(table, {}).items():
                if indexes.get((table, name)) != [(col, "", i, "0") for i, col in enumerate(names, 1)]:
                    fail(error)
            for name, names in indexed.get(table, {}).items():
                if indexes.get((table, name)) != [(col, "", i, "1") for i, col in enumerate(names, 1)]:
                    fail(error)
        edges = rows(
            "SELECT k.TABLE_NAME,k.COLUMN_NAME,k.REFERENCED_TABLE_NAME,k.REFERENCED_COLUMN_NAME,"
            "(k.REFERENCED_TABLE_SCHEMA=DATABASE()),"
            "(r.DELETE_RULE IN ('RESTRICT','NO ACTION') AND r.UPDATE_RULE IN ('RESTRICT','NO ACTION')) "
            "FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
            "ON k.CONSTRAINT_SCHEMA=r.CONSTRAINT_SCHEMA AND k.CONSTRAINT_NAME=r.CONSTRAINT_NAME "
            "AND k.TABLE_NAME=r.TABLE_NAME WHERE k.TABLE_SCHEMA=DATABASE() AND k.TABLE_NAME IN ("
            + table_names + ");"
        )
        if sorted(edges) != sorted(
            [table, col, parent, "id", "1", "1"]
            for table, mappings in parents.items() for col, parent in mappings.items()
        ):
            fail(error)

    def _validate_settings_layout(self):
        columns = self.sql(
            "SELECT CONCAT_WS(':',TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,"
            "IF(COLUMN_KEY='','-',COLUMN_KEY),COALESCE(COLUMN_DEFAULT,'-')) "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN ("
            + _SETTINGS_TABLE_SQL + ");"
        ).decode().splitlines()
        expected = {
            "workspace_duration_policy:id:int:NO:PRI:-",
            "workspace_duration_policy:revision:int:NO:-:-",
            "workspace_duration_policy:options_minutes:json:NO:-:-",
            "workspace_duration_policy:default_request_minutes:int:NO:-:-",
            "workspace_duration_policy:default_renew_minutes:int:NO:-:-",
            "workspace_duration_policy:max_minutes:int:NO:-:-",
            "feishu_sync_schedule:id:int:NO:PRI:-",
            "feishu_sync_schedule:revision:int:NO:-:0",
            "feishu_sync_schedule:interval_seconds:int:YES:-:-",
            "feishu_sync_schedule:worker_default_seconds:int:YES:-:-",
            "feishu_sync_schedule:next_run_at:datetime(6):YES:-:-",
            "feishu_sync_schedule:pending_request_id:binary(16):YES:-:-",
            "feishu_sync_schedule:pending_requested_at:datetime(6):YES:-:-",
            "feishu_sync_schedule:pending_actor_id:binary(16):YES:-:-",
            "feishu_sync_schedule:last_run_id:binary(16):YES:-:-",
            "browser_certificate_observations:id:int:NO:PRI:-",
            "browser_certificate_observations:observed_at:datetime(6):NO:-:-",
            "browser_certificate_observations:expires_at:datetime(6):NO:-:-",
        }
        if set(columns) != expected:
            fail("SETTINGS_SCHEMA_INVALID")

    def _validate_asset_lists_layout(self):
        view = self.sql(
            "SELECT COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='remote_environments' "
            "AND COLUMN_NAME='asset_list_enabled';"
            "SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_KEY FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='remote_environment_assets' "
            "ORDER BY ORDINAL_POSITION;"
            "SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
            "ON k.CONSTRAINT_SCHEMA=r.CONSTRAINT_SCHEMA AND k.CONSTRAINT_NAME=r.CONSTRAINT_NAME "
            "AND k.TABLE_NAME=r.TABLE_NAME WHERE k.TABLE_SCHEMA=DATABASE() AND k.TABLE_NAME='remote_environment_assets' "
            "AND k.REFERENCED_TABLE_SCHEMA=DATABASE() AND k.REFERENCED_COLUMN_NAME='id' AND r.DELETE_RULE IN ('RESTRICT','NO ACTION') "
            "AND ((k.COLUMN_NAME='remote_environment_id' AND k.REFERENCED_TABLE_NAME='remote_environments') "
            "OR (k.COLUMN_NAME='workspace_instance_id' AND k.REFERENCED_TABLE_NAME='workspace_instances'));"
        ).decode().splitlines()
        if view != ["tinyint(1)\tNO\t0", "remote_environment_id\tbinary(16)\tNO\tPRI",
                    "workspace_instance_id\tbinary(16)\tNO\tPRI", "2"]:
            fail("SCHEMA_ASSET_LIST_LAYOUT_INVALID")

    def _validate_hospital_access_layout(self, *, named_rules=False):
        expected_tables = (*HOSPITAL_ACCESS_TABLES, "hospital_grant_rules") if named_rules else HOSPITAL_ACCESS_TABLES
        table_sql = ",".join(f"'{table}'" for table in expected_tables)
        table_filter = "TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + table_sql + ")"
        tables = self.sql(
            "SELECT TABLE_NAME FROM information_schema.TABLES WHERE " + table_filter
            + " AND TABLE_TYPE='BASE TABLE' AND ENGINE='InnoDB' AND TABLE_COLLATION LIKE 'utf8mb4%';"
        ).decode().splitlines()
        if sorted(tables) != sorted(expected_tables):
            fail("SCHEMA_HOSPITAL_ACCESS_LAYOUT_INVALID")

        key = ("binary(16)", "no", "<null>")
        optional_key = ("binary(16)", "yes", "<null>")
        instant = ("datetime(6)", "no", "current_timestamp(6)")
        optional_instant = ("datetime(6)", "yes", "<null>")
        columns = {
            "access_groups": {
                "id": key, "name": ("varchar(120)", "no", "<null>"),
                "name_key": ("varchar(64)", "no", "<null>"),
                "description": ("varchar(500)", "yes", "<null>"), "enabled": ("tinyint(1)", "no", "1"),
                "created_at": instant, "updated_at": instant,
            },
            "access_group_memberships": {"group_id": key, "user_id": key, "created_at": instant},
            "hospital_access_grants": {
                "id": key, "hospital_id": key, "user_id": optional_key, "group_id": optional_key,
                "starts_at": optional_instant, "expires_at": optional_instant, "created_at": instant,
            },
        }
        if named_rules:
            columns["hospital_access_grants"]["rule_id"] = optional_key
            columns["hospital_grant_rules"] = {
                "id": key, "name": ("varchar(120)", "no", "<null>"),
                "user_id": optional_key, "group_id": optional_key, "starts_at": optional_instant,
                "expires_at": optional_instant, "is_default": ("tinyint(1)", "no", "0"),
            }
        expected_columns = ["\t".join((table, field, *definition))
                            for table, fields in columns.items() for field, definition in fields.items()]
        observed_columns = self.sql(
            "SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>') "
            "FROM information_schema.COLUMNS WHERE " + table_filter + ";"
        ).decode().lower().splitlines()
        if sorted(observed_columns) != sorted(expected_columns):
            fail("SCHEMA_HOSPITAL_ACCESS_LAYOUT_INVALID")

        indexes = {
            "access_groups": {"PRIMARY": (0, "id"), "uq_access_groups_name_key": (0, "name_key")},
            "access_group_memberships": {
                "PRIMARY": (0, "group_id", "user_id"), "ix_access_group_memberships_user_group": (1, "user_id", "group_id"),
            },
            "hospital_access_grants": {
                "PRIMARY": (0, "id"), "uq_hospital_access_grants_user_hospital": (0, "user_id", "hospital_id"),
                "uq_hospital_access_grants_group_hospital": (0, "group_id", "hospital_id"),
                "ix_hospital_access_grants_hospital": (1, "hospital_id"),
            },
        }
        regular_indexes = ["ix_access_group_memberships_user_group", "ix_hospital_access_grants_hospital"]
        if named_rules:
            indexes["hospital_access_grants"]["ix_hospital_access_grants_rule"] = (1, "rule_id")
            indexes["hospital_grant_rules"] = {
                "PRIMARY": (0, "id"), "ix_hospital_grant_rules_user": (1, "user_id"),
                "ix_hospital_grant_rules_group": (1, "group_id"),
            }
            regular_indexes.extend(["ix_hospital_access_grants_rule", "ix_hospital_grant_rules_user", "ix_hospital_grant_rules_group"])
        expected_indexes = [f"{table}\t{name}\t{non_unique}\t{index}\t{field}\t<NULL>"
                            for table, fields in indexes.items() for name, (non_unique, *keys) in fields.items()
                            for index, field in enumerate(keys, 1)]
        observed_indexes = self.sql(
            "SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COALESCE(COLUMN_NAME,'<NULL>'),"
            "COALESCE(SUB_PART,'<NULL>') FROM information_schema.STATISTICS WHERE " + table_filter
            + " AND (NON_UNIQUE=0 OR INDEX_NAME IN "
            + "(" + ",".join(f"'{name}'" for name in regular_indexes) + "));"
        ).decode().splitlines()
        if sorted(observed_indexes) != sorted(expected_indexes):
            fail("SCHEMA_HOSPITAL_ACCESS_LAYOUT_INVALID")

        references = self.sql(
            "SELECT k.TABLE_NAME,k.CONSTRAINT_NAME,k.COLUMN_NAME,k.REFERENCED_TABLE_NAME,"
            "k.REFERENCED_COLUMN_NAME,(k.REFERENCED_TABLE_SCHEMA=DATABASE()),"
            "(r.DELETE_RULE IN ('RESTRICT','NO ACTION') AND r.UPDATE_RULE IN ('RESTRICT','NO ACTION')) "
            "FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
            "ON k.CONSTRAINT_SCHEMA=r.CONSTRAINT_SCHEMA AND k.CONSTRAINT_NAME=r.CONSTRAINT_NAME "
            "AND k.TABLE_NAME=r.TABLE_NAME WHERE k.TABLE_SCHEMA=DATABASE() "
            "AND k.TABLE_NAME IN (" + table_sql + ");"
        ).decode().splitlines()
        expected_references = [
            f"{table}\tfk_{table}_{name}\t{field}\t{target}\tid\t1\t1"
            for table, name, field, target in (
                ("access_group_memberships", "group", "group_id", "access_groups"),
                ("access_group_memberships", "user", "user_id", "users"),
                ("hospital_access_grants", "hospital", "hospital_id", "hospitals"),
                ("hospital_access_grants", "user", "user_id", "users"),
                ("hospital_access_grants", "group", "group_id", "access_groups"),
            )
        ]
        if named_rules:
            expected_references.extend([
                "hospital_access_grants\tfk_hospital_access_grants_rule\trule_id\thospital_grant_rules\tid\t1\t1",
                "hospital_grant_rules\tfk_hospital_grant_rules_user\tuser_id\tusers\tid\t1\t1",
                "hospital_grant_rules\tfk_hospital_grant_rules_group\tgroup_id\taccess_groups\tid\t1\t1",
            ])
        if sorted(references) != sorted(expected_references):
            fail("SCHEMA_HOSPITAL_ACCESS_LAYOUT_INVALID")

        checks = self.sql(
            "SELECT t.TABLE_NAME,t.CONSTRAINT_NAME,t.ENFORCED,c.CHECK_CLAUSE "
            "FROM information_schema.TABLE_CONSTRAINTS t JOIN information_schema.CHECK_CONSTRAINTS c "
            "ON t.CONSTRAINT_SCHEMA=c.CONSTRAINT_SCHEMA AND t.CONSTRAINT_NAME=c.CONSTRAINT_NAME "
            "WHERE t.TABLE_SCHEMA=DATABASE() AND t.CONSTRAINT_TYPE='CHECK' "
            "AND t.TABLE_NAME IN (" + table_sql + ");"
        ).decode().splitlines()
        expected_checks = [
            "hospital_access_grants\tck_hospital_access_grants_principal\tYES\t"
            "(((`user_id` is not null) and (`group_id` is null)) or ((`user_id` is null) and (`group_id` is not null)))",
            "hospital_access_grants\tck_hospital_access_grants_window\tYES\t"
            "((`starts_at` is null) or (`expires_at` is null) or (`starts_at` < `expires_at`))",
        ]
        if named_rules:
            expected_checks += [row.replace("hospital_access_grants", "hospital_grant_rules") for row in expected_checks]
        if sorted(checks) != sorted(expected_checks):
            fail("SCHEMA_HOSPITAL_ACCESS_LAYOUT_INVALID")

    def assert_empty_hospital_access(self):
        rows = self.sql(";".join(f"SELECT COUNT(*) FROM {table}" for table in HOSPITAL_ACCESS_TABLES) + ";")
        if rows.decode().splitlines() != ["0"] * len(HOSPITAL_ACCESS_TABLES):
            fail("SCHEMA_HOSPITAL_ACCESS_INITIAL_STATE_INVALID")

    def hospital_access_baseline(self):
        """Independently confirm the approved legacy grant import using one read view."""
        group_id = f"X'{_HOSPITAL_ACCESS_BASELINE_GROUP.hex}'"
        rows = self.sql(
            "SELECT 'user',LOWER(HEX(id)) FROM users WHERE BINARY role='OPERATOR' "
            "AND BINARY status='ACTIVE' UNION ALL "
            "SELECT 'hospital',LOWER(HEX(h.id)) FROM hospitals h WHERE h.feishu_record_id IS NOT NULL "
            "AND h.enabled IS TRUE AND EXISTS (SELECT 1 FROM remote_environments e "
            "WHERE e.hospital_id=h.id AND BINARY e.status='ENABLED') UNION ALL "
            "SELECT 'group',CONCAT(name_key,':',enabled) FROM access_groups WHERE id=" + group_id +
            " UNION ALL SELECT 'member',LOWER(HEX(user_id)) FROM access_group_memberships "
            "WHERE group_id=" + group_id +
            " UNION ALL SELECT 'grant',IF(starts_at IS NULL AND expires_at IS NULL AND user_id IS NULL,"
            "LOWER(HEX(hospital_id)),'INVALID') FROM hospital_access_grants WHERE group_id=" + group_id +
            " UNION ALL SELECT 'audit',CAST(change_summary AS CHAR CHARACTER SET utf8mb4) FROM audit_logs "
            "WHERE BINARY action='HOSPITAL_ACCESS_BASELINE_IMPORTED' AND BINARY object_type='ACCESS_GROUP' "
            "AND object_id=" + group_id + " AND actor_user_id IS NULL AND BINARY result='SUCCESS';"
        ).decode().splitlines()
        parts = {label: [] for label in ("user", "hospital", "group", "member", "grant", "audit")}
        try:
            for line in rows:
                label, value = line.split("\t", 1)
                parts[label].append(value)
            if (
                parts["group"] != [_HOSPITAL_ACCESS_BASELINE_NAME_KEY + ":1"]
                or len(parts["audit"]) != 1
                or sorted(parts["user"]) != sorted(parts["member"])
                or sorted(parts["hospital"]) != sorted(parts["grant"])
                or any(not re.fullmatch("[0-9a-f]{32}", value)
                       for label in ("user", "hospital") for value in parts[label])
            ):
                fail("SCHEMA_HOSPITAL_ACCESS_BASELINE_INVALID")
            snapshot = {
                "schema": "remote-ops-legacy-hospital-access-v1",
                "user_ids": [str(uuid.UUID(hex=value)) for value in sorted(parts["user"])],
                "hospital_ids": [str(uuid.UUID(hex=value)) for value in sorted(parts["hospital"])],
            }
            receipt = {
                "snapshot_sha256": sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("ascii")),
                "operator_count": len(parts["user"]),
                "hospital_count": len(parts["hospital"]),
            }
            if canonical_bytes(json.loads(parts["audit"][0])) != canonical_bytes(receipt):
                fail("SCHEMA_HOSPITAL_ACCESS_BASELINE_CHANGED")
            return receipt
        except (KeyError, ValueError):
            fail("SCHEMA_HOSPITAL_ACCESS_BASELINE_INVALID")

    def _validate_fe010_layout(self, tables, flags):
        """Require the new durable storage before a retained head is accepted."""
        table_names = ",".join("'" + table + "'" for table in tables)
        rows = self.sql(
            "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
            "AND ENGINE='InnoDB' AND TABLE_COLLATION LIKE 'utf8mb4%' AND TABLE_NAME IN ("
            + table_names + ");"
        ).strip()
        if rows != str(len(tables)).encode():
            fail("SCHEMA_FE010_LAYOUT_INVALID")
        for table, column in flags:
            setting = self.sql(
                "SELECT COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='" + table
                + "' AND COLUMN_NAME='" + column + "';"
            ).strip()
            if setting != b"tinyint(1)\tNO\t0":
                fail("SCHEMA_FE010_LAYOUT_INVALID")

    def _validate_onboarding_schema(self, revision):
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
        if revision in {BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
            names["resource_onboarding_operations"].add("vm_power_enabled")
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

    def _validate_ldap_schema(self, *, revision=BACKEND_0027):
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
        if revision in {BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
            expected["ldap_identity_states"]["self_enrolled_at"] = ("datetime(6)", "YES")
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
        if getattr(self, "source_head", SOURCE_HEAD) in {
            BACKEND_0026, BACKEND_0027, FE010_BACKEND_HEAD, BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041,
        }:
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
        if getattr(self, "source_head", SOURCE_HEAD) in {BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041} or (
            getattr(self, "target_head", None) in {BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}
            and self.sql("SELECT version_num FROM alembic_version;").strip() in {BACKEND_0033.encode(), BACKEND_0034.encode(), BACKEND_0035.encode(), BACKEND_0036.encode(), BACKEND_0037.encode(), BACKEND_0038.encode(), BACKEND_0039.encode(), BACKEND_0040.encode(), BACKEND_0041.encode()}
        ):
            # A release may keep a known parked VM, but cannot overtake a dispatched
            # command or a reservation still waiting for its original lease.
            # A host restart can also leave an explicitly enrolled 0040 desktop
            # dormant. Never treat that new phase as idle on a 0039 source.
            dormant = ""
            if getattr(self, "source_head", None) in {BACKEND_0040, BACKEND_0041} or (
                getattr(self, "target_head", None) == BACKEND_0040
                and self.sql("SELECT version_num FROM alembic_version;").splitlines() == [BACKEND_0040.encode()]
            ):
                dormant = (
                    " AND NOT (BINARY c.phase='DORMANT' AND c.operation_id IS NULL AND c.idle_due_at IS NULL "
                    "AND EXISTS (SELECT 1 FROM vm_power_enrollments e WHERE e.instance_id=c.instance_id "
                    "AND BINARY e.target_digest=BINARY c.target_digest AND e.environment_id=c.scope_environment_id "
                    "AND (BINARY e.mode='ALWAYS_ON' OR (BINARY e.mode='AUTO' AND e.exclusive=1))))"
                )
            queries.extend([
                "SELECT COUNT(*) FROM vm_power_controls c WHERE wake_request_id IS NOT NULL "
                "OR phase IS NULL OR (BINARY phase NOT IN ('ONLINE','IDLE','PARKED')" + dormant + ") "
                "OR (enabled=1 AND capability_observed_at>=UTC_TIMESTAMP(6)-INTERVAL 90 SECOND)",
                "SELECT COUNT(*) FROM vm_power_operations WHERE state IS NULL "
                "OR BINARY state NOT IN ('SUCCEEDED','FAILED')",
                "SELECT COUNT(*) FROM workspace_lease_acquisitions WHERE lease_id IS NULL "
                "AND BINARY result_error_code='WORKSPACE_STARTING'",
            ])
        if getattr(self, "source_head", None) == BACKEND_0041 or (
            getattr(self, "target_head", None) == BACKEND_0041
            and self.sql("SELECT version_num FROM alembic_version;").strip() == BACKEND_0041.encode()
        ):
            queries.extend([
                "SELECT COUNT(*) FROM vm_asset_networks WHERE reservation IS NOT NULL",
                "SELECT COUNT(*) FROM vm_network_waits WHERE finished IS NULL OR finished<>1",
            ])
        if getattr(self, "source_head", None) in {BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041} or (
            getattr(self, "target_head", None) in {BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}
            and self.sql("SELECT version_num FROM alembic_version;").strip() in {BACKEND_0035.encode(), BACKEND_0036.encode(), BACKEND_0037.encode(), BACKEND_0038.encode(), BACKEND_0039.encode(), BACKEND_0040.encode(), BACKEND_0041.encode()}
        ):
            queries.append(
                "SELECT COUNT(*) FROM vm_snapshot_operations WHERE active_instance_id IS NOT NULL "
                "OR state IS NULL OR BINARY state NOT IN ('SUCCEEDED','FAILED')"
            )
        if self.retains_gateway_schema:
            queries.append(
                "SELECT COUNT(*) FROM workspace_collaborations "
                "WHERE active_parent_id IS NOT NULL OR BINARY state<>'closed' OR release_after_close<>0 "
                "OR (activated_at IS NOT NULL AND (stop_generation IS NULL OR stop_operation_id IS NULL "
                "OR close_witness_id IS NULL OR close_runtime_generation IS NULL))"
            )
        # Schema-specific queue names/columns are fixed in this source, never supplied by a caller.
        raw = self.sql(";".join(queries) + ";").decode().splitlines()
        if raw != ["0"] * len(queries):
            fail("SCHEMA_WRITER_ACTIVITY_PRESENT")
        if self.paired:
            self.gateway().assert_no_activity()

    def data_projection_exclusions(self):
        source_head = getattr(self, "source_head", SOURCE_HEAD)
        if source_head == BACKEND_0024:
            return " AND NOT (TABLE_NAME='workspace_instances' AND COLUMN_NAME='registration_source_marker')"
        if source_head == BACKEND_0025:
            # The 025 marker is existing business provenance. Only the two
            # additive 026 tables are absent from the source data projection.
            return " AND TABLE_NAME NOT IN ('resource_onboarding_operations','guacamole_maintenance_fence')"
        if source_head == BACKEND_0026:
            return (" AND TABLE_NAME NOT IN ('ldap_identity_states','ldap_source_limits','auth_admin_guard')"
                    " AND NOT (TABLE_NAME='auth_sessions' AND COLUMN_NAME IN ('ldap_verified_at','ldap_identity_key'))")
        if source_head == BACKEND_0027:
            return (
                " AND TABLE_NAME NOT IN ('workspace_collaborations','collaboration_pairing_codes',"
                "'collaboration_recipient_confirmations','collaboration_operations')"
                " AND NOT (TABLE_NAME='workspace_instances' AND COLUMN_NAME='collaboration_enabled')"
                " AND NOT (TABLE_NAME='guacamole_launch_intents' AND COLUMN_NAME='collaboration_tracking')"
            )
        if source_head == FE010_BACKEND_HEAD and self.target_head == BACKEND_0029:
            return (
                " AND TABLE_NAME<>'remote_environment_assets'"
                " AND NOT (TABLE_NAME='remote_environments' AND COLUMN_NAME='asset_list_enabled')"
            )
        if source_head == BACKEND_0029 and self.target_head == BACKEND_0030:
            return " AND TABLE_NAME NOT IN (" + _HOSPITAL_ACCESS_TABLE_SQL + ")"
        if (source_head, self.target_head) == (BACKEND_0038, BACKEND_0039):
            return (" AND NOT (TABLE_NAME='remote_environments' "
                    "AND COLUMN_NAME IN ('access_bastion_url','access_vpn_entry','bastion_name'))")
        if (source_head, self.target_head) == (BACKEND_0040, BACKEND_0041):
            return " AND TABLE_NAME NOT IN ('vm_asset_networks','vm_network_waits')"
        if (source_head, self.target_head) == (BACKEND_0039, BACKEND_0040):
            return " AND TABLE_NAME NOT IN ('vm_capacity_nodes','vm_capacity_samples','vm_power_enrollments')"
        if (source_head, self.target_head) == (BACKEND_0037, BACKEND_0038):
            return (" AND NOT (TABLE_NAME='workspace_leases' "
                    "AND COLUMN_NAME IN ('allocated_proxmox_vm_id','allocated_vm_name'))")
        if (source_head, self.target_head) == (BACKEND_0036, BACKEND_0037):
            return (" AND TABLE_NAME<>'hospital_grant_rules'"
                    " AND NOT (TABLE_NAME='hospital_access_grants' AND COLUMN_NAME='rule_id')")
        if self.target_head == BACKEND_0036 and source_head in {BACKEND_0034, BACKEND_0035}:
            new_tables = "'vm_snapshot_scope_bindings'"
            if source_head == BACKEND_0034:
                new_tables += "," + _SNAPSHOT_TABLE_SQL
            return " AND TABLE_NAME NOT IN (" + new_tables + ")"
        if (source_head, self.target_head) == (BACKEND_0034, BACKEND_0035):
            return " AND TABLE_NAME NOT IN (" + _SNAPSHOT_TABLE_SQL + ")"
        if self.target_head == BACKEND_0034 and source_head in {BACKEND_0032, BACKEND_0033}:
            # Additive columns only. Existing pilot operations and preferences remain in the digest.
            new_columns = (
                " AND NOT (TABLE_NAME='workspace_instances' AND COLUMN_NAME IN ('vm_power_enabled','vm_power_revision'))"
                " AND NOT (TABLE_NAME='resource_onboarding_operations' AND COLUMN_NAME='vm_power_enabled')"
            )
            new_tables = " AND TABLE_NAME NOT IN (" + _POWER_TABLE_SQL + ")" if source_head == BACKEND_0032 else ""
            return new_tables + new_columns
        if (source_head, self.target_head) == (BACKEND_0032, BACKEND_0033):
            return " AND TABLE_NAME NOT IN (" + _POWER_TABLE_SQL + ")"
        if (source_head, self.target_head) == (BACKEND_0031, BACKEND_0032):
            return " AND TABLE_NAME NOT IN (" + _SETTINGS_TABLE_SQL + ")"
        if (source_head, self.target_head) == (BACKEND_0030, BACKEND_0031):
            return " AND NOT (TABLE_NAME='ldap_identity_states' AND COLUMN_NAME='self_enrolled_at')"
        return ""

    def data_digest(self):
        """Stream deterministic existing columns; no row values are stored/logged."""
        rows = (
            self.sql(
                "SELECT TABLE_NAME,COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME<>'alembic_version'"
                + self.data_projection_exclusions() + " ORDER BY TABLE_NAME,ORDINAL_POSITION;"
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
        result = {
            "schema": self.schema(),
            "data": self.data_digest(),
            "data_objects": {role: self.identity(self.service(role)) for role in DATA},
            "data_lifetimes": {
                role: self._stop_state(self.service(role)) for role in DATA
            },
            "writers": {role: self.identity(self.service(role)) for role in self.writers},
        }
        if self.paired:
            gateway = self.gateway()
            result["gateway_schema"] = gateway.schema()
            result["gateway_data"] = gateway.data_digest()
        return result

    def assert_writer_inventory(self):
        expected = {self.service(role)["Id"] for role in self.writers} | {
            self.spec["database"]["id"]
        }
        networks = set(self.spec["database"]["networks"])
        if self.paired:
            gateway_db = self.spec["gateway"]["database"]
            expected.add(gateway_db["id"])
            networks.update(gateway_db["networks"])
        for network in networks:
            ids = (
                self.run(["ps", "-q", "--no-trunc", "--filter", "network=" + network])
                .decode()
                .split()
            )
            for cid in ids:
                if cid in expected:
                    continue
                if self.paired:
                    fail("SCHEMA_UNPLANNED_DATABASE_WRITER")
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

    def _writer_stop_signal(self, role, state):
        if not self.paired or role not in PAIRED_INTERRUPT_WORKERS:
            return 15
        entrypoint, command = PAIRED_INTERRUPT_WORKERS[role]
        source = self.spec["gateway"]["source"] if role == "gateway-worker" else self.spec["source"]
        if (
            state["entrypoint"] != entrypoint
            or state["cmd"] != command
            or state["stop_signal"] not in (None, "", "SIGTERM", "15")
            or state["identity"]["image_id"] != source["image_id"]
        ):
            fail("SCHEMA_PAIRED_STOP_SOURCE_MISMATCH")
        # Python's default SIGINT handler is effective for a worker running as
        # PID 1 even if it has no handler installed for SIGTERM.
        return 2

    def _writer_stop_argv(self, cid, signal):
        override = ["--signal", "SIGINT"] if signal == 2 else []
        return [self.docker, "stop", *override, "--time", "60", cid]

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
        rows = {role: self.service(role) for role in self.writers}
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
        writer_states = {role: self._stop_state(row) for role, row in rows.items()}
        signals = {role: self._writer_stop_signal(role, state) for role, state in writer_states.items()}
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
            "writer_states": writer_states,
            "stop_parameters": {"seconds": 60, "default_signal": 15},
            "event_ready": recorder.ready,
        }
        if self.paired:
            intent["paired_stop_signals"] = signals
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
                "argv": self._writer_stop_argv(row["Id"], signals[role]),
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
                "kind": "NATIVE_SIGINT_STOP" if signals[role] == 2 else "NATIVE_EXIT_ZERO",
            }
            if record["exit_code"] == 137:
                if self.paired or not policy or role not in LEGACY_COMMANDS:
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
        if self.paired and intent.get("paired_stop_signals") != {
            role: self._writer_stop_signal(role, intent["writer_states"][role])
            for role in self.writers
        }:
            fail("SCHEMA_PAIRED_STOP_SIGNAL_CHANGED")
        for role in self.writers:
            row = self.service(role)
            initial = intent["writer_states"][role]
            post = self._stop_state(row)
            expected_signal = self._writer_stop_signal(role, initial)
            if (
                self.identity(row) != baseline["writers"][role]
                or row["State"]["Running"]
                or row["State"].get("Pid") != 0
                or row["State"].get("Status") != "exited"
                or row["State"].get("OOMKilled") is not False
                or row["State"].get("StartedAt") != initial["started_at"]
                or row.get("RestartCount") != initial["restart_count"]
                or self.paired and any(
                    post[key] != initial[key] for key in ("entrypoint", "cmd", "stop_signal", "stop_timeout")
                )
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
                != self._writer_stop_argv(row["Id"], expected_signal)
                or expected_signal == 2 and result.get("kind") != "NATIVE_SIGINT_STOP"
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
            expected_kills = [expected_signal, 9] if row["State"]["ExitCode"] == 137 else [expected_signal]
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
                    self.paired
                    or not policy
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
            elif row["State"]["ExitCode"] not in (
                {0, 130} if expected_signal == 2 else {0, 143} if self.paired else {0}
            ):
                fail("SCHEMA_WRITER_STOP_UNCONFIRMED")
        if self.stop_events is not None:
            captured = persisted_events + self.stop_events.snapshot()
            migrations = {self.migration_role: self}
            if self.paired:
                gateway = self.gateway()
                migrations[gateway.migration_role] = gateway
            for role, migration in migrations.items():
                migration_events = {canonical_bytes(e): e for e in captured if e["role"] == role}
                if migration_events:
                    migration._confirm_migration_events(list(migration_events.values()))
            for event in captured:
                if event["action"] in [
                    "start",
                    "restart",
                    "unpause",
                    "pause",
                    "destroy",
                ] and (
                    event["role"] in (*self.writers, *DATA)
                    or event["role"]
                    not in (
                        *DATA,
                        "frontend",
                        "gateway",
                        "gateway-worker",
                        "guacamole",
                        *migrations,  # The exact native CID passed the check above.
                    )
                ):
                    fail("SCHEMA_WRITER_RESTART_OR_FOREIGN_EFFECT")
        self.assert_no_activity()
        self.assert_no_writer_connections()
        if self.paired:
            self.gateway().assert_no_writer_connections()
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

    def assert_no_writer_connections(self):
        user = self.values[self.database_user_key].replace("'", "''")
        if self.sql(
            "SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE USER='"
            + user + "' AND ID<>CONNECTION_ID();"
        ).strip() != b"0":
            fail("SCHEMA_WRITER_CONNECTION_REMAINS")

    def backup(self):
        path = self.directory / self.backup_file
        receipt = self.directory / "backup-result.json"
        if receipt.exists():
            return self.read_backup()
        if path.exists():
            fail("SCHEMA_BACKUP_UNCONFIRMED")
        # Reuse the read path's exact container/role/volume assertion.
        self.mysql_argv("SELECT 1;")
        args = [
            "exec",
            self.spec["database"]["id"],
            "sh",
            "-eu",
            "-c",
            f'MYSQL_PWD="$(cat {self.root_password_file})"; export MYSQL_PWD; exec mysqldump --protocol=TCP --host=127.0.0.1 --user=root --single-transaction --skip-lock-tables --hex-blob --routines --events --triggers --set-gtid-purged=OFF --no-tablespaces --databases "$@"',
            "remoteops-schema-backup",
            self.values[self.database_name_key],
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
        path = self.directory / self.backup_file
        if result.get("path") != str(path):
            fail("SCHEMA_BACKUP_CHANGED")
        raw = read_ordinary(path, private=True)
        if (
            len(raw) != result["bytes"]
            or sha256(raw) != result["sha256"]
            or result["native_exit"] != 0
            or result["database"] != self.spec["database"]
            or result.get("head") != self.source_head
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
            if self.paired:
                missing = {
                    f"Error: No such object: {name}",
                    f"error: no such object: {name}",
                    f"Error response from daemon: No such container: {name}",
                }
                if (
                    r.returncode != 1 or r.stdout.strip() not in {b"", b"[]"}
                    or r.stderr.decode(errors="replace").strip() not in missing
                ):
                    fail("SCHEMA_MIGRATION_OBSERVATION_UNKNOWN")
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
            or labels.get("com.docker.compose.service") != self.migration_role
            or labels.get("com.docker.compose.project.working_dir")
            != self.plan.version_root
        ):
            fail("SCHEMA_MIGRATION_IDENTITY_INVALID")
        return row

    def _read_migration_intent(self):
        issued = read_private_json(self.directory / "migration-issued.json")
        if (issued.get("operation_id") != self.plan.operation_id
                or issued.get("phase") != "MIGRATION_ISSUED"
                or issued.get("plan_sha256") != sha256(canonical_bytes(self.plan.as_dict()))
                or issued.get("database") != self.spec["database"]
                or issued.get("image_id") != self.spec["target"]["image_id"]
                or issued.get("container_name") != self.spec["migration_container"]
                or issued.get("stop_intent_sha256") != sha256(read_ordinary(
                    self.quiescence_directory / "writer-stop-intent.json", private=True))
                or issued.get("quiescence_sha256") != sha256(read_ordinary(
                    self.quiescence_directory / "writer-quiescence-result.json", private=True))
                or issued.get("backup_sha256") != self.read_backup()["sha256"]):
            fail("SCHEMA_MIGRATION_EVENT_INTENT_INVALID")
        return issued

    def _confirm_migration_events(self, events):
        """No role-wide exception: only this issued one-shot's proven epoch."""
        if any(not (self.directory / name).exists() for name in
               ("migration-issued.json", "migration-result.json")):
            fail("SCHEMA_MIGRATION_EVENT_UNISSUED")
        issued = self._read_migration_intent()
        proof = read_private_json(self.directory / "migration-result.json")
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

    def assert_hospital_access_target(self):
        """Confirm the exact four-role projection before a scoped writer can start."""
        from .config import _hospital_access_roles

        root, rendered = self._target_rendered()
        values = parse_env(read_ordinary(root / ".env", private=True).decode())
        compose = read_ordinary(root / "docker-compose.yml", private=True).decode()
        _hospital_access_roles({}, rendered, compose, values)
        if values.get(HOSPITAL_ACCESS_KEY) != "true":
            fail("SCHEMA_HOSPITAL_ACCESS_TARGET_UNVERIFIED")
        try:
            with zipfile.ZipFile(root / "extensions" / "remote-ops-guacamole.jar") as jar:
                names = jar.namelist()
                path = "org/apache/guacamole/remoteops/"
                if any(names.count(path + name) != 1 for name in (
                    "SessionAuthorizationWatchdog.class", "ProductionTunnelEventListener.class",
                    "RuntimeSettings.class",
                )) or HOSPITAL_ACCESS_KEY.encode() not in jar.read(path + "RuntimeSettings.class"):
                    fail("SCHEMA_HOSPITAL_ACCESS_TARGET_UNVERIFIED")
        except (OSError, zipfile.BadZipFile, KeyError):
            fail("SCHEMA_HOSPITAL_ACCESS_TARGET_UNVERIFIED")

    def assert_hospital_access_source(self):
        """Detect actual scope drift before replacing any source role."""
        enabled = self.values.get(HOSPITAL_ACCESS_KEY) == "true"
        for role, key in HOSPITAL_ACCESS_ROLE_KEYS.items():
            environment = self.service(role)["Config"].get("Env") or []
            observed = [entry.partition("=")[2] for entry in environment if entry.startswith(key + "=")]
            if observed not in ((["true"],) if enabled else ([], ["false"])):
                fail("SCHEMA_HOSPITAL_ACCESS_SOURCE_CHANGED")

    def confirm_target_roles(self, admission_before):
        """Read the exact desired execution configuration; never recreate it."""
        from .source_material import validate_projected_container

        root, rendered = self._target_rendered()
        manifest = json.loads(read_ordinary(root / "offline-images/MANIFEST.json"))
        images = {item["image"]: item["image_id"] for item in manifest}
        for role in self.plan.services:
            if (
                role == "app-migrate"
                or self.paired and role == "gateway-migrate"
                or role == "proxmox-refresh-worker" and not admission_before
            ):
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
        rendered["services"][self.migration_role]["image"] = self.spec["target"]["image_id"]
        validate_projected_container(
            row, role=self.migration_role, project=self.plan.project, root=root,
            config_files=str(root / "docker-compose.yml") + "," + str(self.directory / "migration-compose.json"),
            rendered=rendered, image=self.inspect(self.spec["target"]["image_id"]))

    def issue_migration(self):
        if self.retained_rollback:
            fail("SCHEMA_ROLLBACK_DDL_FORBIDDEN")
        if self.paired and (self.directory / "migration-issued.json").exists():
            fail("SCHEMA_MIGRATION_ALREADY_ISSUED")
        if self.migration_object() is not None:
            fail("SCHEMA_MIGRATION_ALREADY_EXISTS")
        if self.paired and self.schema()["head"] != self.source_head:
            fail("SCHEMA_MIGRATION_SOURCE_HEAD_CHANGED")
        root = Path(self.plan.version_root)
        override = self.directory / "migration-compose.json"
        payload = canonical_bytes(
            {"services": {self.migration_role: {"image": self.spec["target"]["image_id"]}}}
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
            "stop_intent_sha256": sha256(read_ordinary(self.quiescence_directory / "writer-stop-intent.json", private=True)),
            "quiescence_sha256": sha256(read_ordinary(self.quiescence_directory / "writer-quiescence-result.json", private=True)),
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
                self.migration_role,
            ],
            timeout=60,
        )
        row = self.migration_object()
        if row is None:
            fail("SCHEMA_MIGRATION_ISSUED_UNKNOWN")
        self.run(["wait", row["Id"]], timeout=300)
        return self.confirm_migration()

    def confirm_migration(self):
        if self.paired:
            self._read_migration_intent()
        row = self.migration_object()
        if (
            row is None
            or row["State"]["Running"]
            or row["State"].get("Status") != "exited"
            or row["State"].get("ExitCode") != 0
            or self.paired and (
                row["State"].get("Pid") != 0
                or row["State"].get("OOMKilled") is not False
                or row.get("RestartCount") != 0
            )
        ):
            fail("SCHEMA_MIGRATION_PROOF_UNAVAILABLE")
        if self.paired:
            self._verify_migration_execution(row)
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
        if self.target_head == BACKEND_0029:
            joins = (
                " FROM remote_environments e JOIN workspace_instances w ON "
                "(e.workspace_policy='DEDICATED' AND w.dedicated_environment_id=e.id) OR "
                "(e.workspace_policy='POOL' AND w.pool_id=e.workspace_pool_id)"
            )
            projected = self.sql(
                "SELECT COUNT(*) FROM remote_environments WHERE asset_list_enabled<>1;"
                "SELECT COUNT(*) FROM remote_environment_assets;"
                "SELECT COUNT(*)" + joins + ";"
                "SELECT COUNT(*)" + joins + " WHERE NOT EXISTS (SELECT 1 FROM remote_environment_assets a "
                "WHERE a.remote_environment_id=e.id AND a.workspace_instance_id=w.id);"
            ).decode().splitlines()
            if len(projected) != 4 or projected[0] != "0" or projected[1] != projected[2] or projected[3] != "0":
                fail("SCHEMA_ASSET_LIST_BACKFILL_INVALID")
        previous = self.directory / "migration-result.json"
        output_path = self.directory / "migration-output.private"
        known = read_private_json(previous) if self.paired and previous.exists() else None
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
        if (self.source_head, self.target_head) == (BACKEND_0029, BACKEND_0030):
            # Check the actual empty state before recording the native proof.
            # A lost target-up reply must not reclassify subsequent valid
            # 0030 writes as part of the original migration.
            if known is None:
                self.assert_empty_hospital_access()
            receipt["hospital_access_initial_state"] = "EMPTY"
        if (self.source_head, self.target_head) == (BACKEND_0030, BACKEND_0031):
            if known is None:
                self.assert_empty_domain_admission()
            receipt["domain_admission_initial_state"] = "EMPTY"
        if self.source_head == BACKEND_0032 and self.target_head in {BACKEND_0033, BACKEND_0034}:
            if known is None:
                self.assert_empty_power_state()
            receipt["vm_power_initial_state"] = "EMPTY"
        if self.target_head == BACKEND_0034 and self.source_head in {BACKEND_0032, BACKEND_0033}:
            if known is None:
                self.assert_migrated_power_preferences()
            receipt["asset_power_preferences_verified"] = True
        if self.source_head == BACKEND_0034 and self.target_head in {BACKEND_0035, BACKEND_0036}:
            if known is None:
                counts = self.sql("SELECT COUNT(*) FROM vm_snapshot_operations;SELECT COUNT(*) FROM vm_snapshot_capabilities;")
                if counts.splitlines() != [b"0", b"0"]:
                    fail("SCHEMA_SNAPSHOT_INITIAL_STATE_INVALID")
            receipt["snapshot_initial_state"] = "EMPTY"
        if self.target_head == BACKEND_0036 and self.source_head in {BACKEND_0034, BACKEND_0035}:
            if known is None and self.sql("SELECT COUNT(*) FROM vm_snapshot_scope_bindings;").strip() != b"0":
                fail("SCHEMA_SNAPSHOT_SCOPE_INITIAL_STATE_INVALID")
            receipt["snapshot_scope_initial_state"] = "EMPTY"
        if (self.source_head, self.target_head) == (BACKEND_0036, BACKEND_0037):
            if known is None:
                invalid = self.sql(
                    "SELECT COUNT(*) FROM hospital_access_grants g LEFT JOIN hospital_grant_rules r ON r.id=g.rule_id "
                    "WHERE r.id IS NULL OR NOT (r.user_id <=> g.user_id) OR NOT (r.group_id <=> g.group_id) "
                    "OR NOT (r.starts_at <=> g.starts_at) OR NOT (r.expires_at <=> g.expires_at);"
                )
                if invalid.strip() != b"0":
                    fail("SCHEMA_GRANT_RULE_BACKFILL_INVALID")
            receipt["grant_rule_backfill_verified"] = True
        if (self.source_head, self.target_head) == (BACKEND_0040, BACKEND_0041):
            if known is None and self.sql("SELECT COUNT(*) FROM vm_asset_networks;SELECT COUNT(*) FROM vm_network_waits;").splitlines() != [b"0", b"0"]:
                fail("SCHEMA_NETWORK_INITIAL_STATE_INVALID")
            receipt["network_initial_state"] = "EMPTY"
        if (self.source_head, self.target_head) == (BACKEND_0039, BACKEND_0040):
            if known is None:
                self.assert_empty_capacity_state()
            receipt["capacity_initial_state"] = "EMPTY"
        if known is not None:
            receipt["confirmed_at_ns"] = known.get("confirmed_at_ns")
            if known != receipt or read_ordinary(output_path, private=True) != output:
                fail("SCHEMA_MIGRATION_PROOF_CHANGED")
            return known
        if self.paired and output_path.exists():
            if read_ordinary(output_path, private=True) != output:
                fail("SCHEMA_MIGRATION_PROOF_CHANGED")
        else:
            atomic_write(output_path, output, mode=0o600)
        atomic_write(
            previous,
            canonical_bytes(receipt),
            mode=0o600,
            replace=not self.paired,
        )
        return receipt

    def assert_data(self, baseline):
        self.assert_objects(baseline)
        if self.data_digest() != baseline["data"]:
            fail("SCHEMA_EXISTING_DATA_CHANGED")
        if self.paired and self.gateway().data_digest() != baseline.get("gateway_data"):
            fail("SCHEMA_GATEWAY_EXISTING_DATA_CHANGED")
        if (self.source_head, self.target_head) == (BACKEND_0029, BACKEND_0030):
            if self.schema()["head"] == BACKEND_0030:
                self.assert_empty_hospital_access()
        if (self.source_head, self.target_head) == (BACKEND_0030, BACKEND_0031):
            if self.schema()["head"] == BACKEND_0031:
                self.assert_empty_domain_admission()

    def assert_empty_power_state(self):
        tables, _, _ = power_schema_definition()
        counts = self.sql(";".join("SELECT COUNT(*) FROM " + name for name in tables) + ";")
        if counts.splitlines() != [b"0"] * len(tables):
            fail("SCHEMA_VM_POWER_INITIAL_STATE_INVALID")

    def assert_empty_capacity_state(self):
        counts = self.sql(
            "SELECT COUNT(*) FROM vm_capacity_nodes;"
            "SELECT COUNT(*) FROM vm_capacity_samples;"
            "SELECT COUNT(*) FROM vm_power_enrollments;"
        )
        if counts.splitlines() != [b"0", b"0", b"0"]:
            fail("SCHEMA_CAPACITY_INITIAL_STATE_INVALID")

    def assert_migrated_power_preferences(self):
        counts = self.sql(
            "SELECT COUNT(*) FROM workspace_instances a LEFT JOIN vm_power_controls c "
            "ON c.instance_id=a.id AND c.revision>0 WHERE a.vm_power_enabled<>COALESCE(c.enabled,1) "
            "OR a.vm_power_revision<>COALESCE(c.revision,0);"
            "SELECT COUNT(*) FROM resource_onboarding_operations WHERE vm_power_enabled<>1;"
        )
        if counts.splitlines() != [b"0", b"0"]:
            fail("SCHEMA_POWER_PREFERENCE_MIGRATION_INVALID")

    def assert_empty_domain_admission(self):
        count = self.sql(
            "SELECT COUNT(*) FROM ldap_identity_states WHERE self_enrolled_at IS NOT NULL;"
        ).strip()
        if count != b"0":
            fail("SCHEMA_DOMAIN_ADMISSION_INITIAL_STATE_INVALID")

    def _assert_guacd_replacement(self, baseline, row, replacement, target_required):
        old = baseline["data_objects"]["guacd"]
        lifetime = baseline["data_lifetimes"]["guacd"]
        source, target = replacement["source"], replacement["target"]
        volume = replacement["transfer_volume"]
        tags = {source["tag"], target["tag"]}
        same_image = source["image_id"] == target["image_id"]
        retag = replacement.get("retag_provenance")
        if (
            source["object"] != old or source["image_id"] != old["image_id"]
            or replacement["guac_db"] != baseline["data_objects"]["guac-db"]
            or len(tags) != 2
            or (retag is None and (same_image or STOCK_GUACD_IMAGE not in tags))
            or (retag is not None and (
                not same_image or any(not tag.startswith("remote-ops/guacd:") for tag in tags)
            ))
        ):
            fail("SCHEMA_GUACD_REPLACEMENT_UNBOUND")
        if retag is not None:
            labels = row["Config"].get("Labels") or {}
            expected = guacd_retag_labels(retag, source["image_id"])
            if any(labels.get(key) != value for key, value in expected.items()):
                fail("SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED")
        actual = self.identity(row)
        state = row["State"]
        tag = row["Config"].get("Image")
        if (
            state.get("Running") is not True or state.get("Status") != "running"
            or state.get("Paused") is not False or state.get("Restarting") is not False
            or state.get("OOMKilled") is not False
            or actual["mounts"] != old["mounts"] or actual["networks"] != old["networks"]
        ):
            fail("SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED")
        actual_lifetime = self._stop_state(row)
        if tag == source["tag"] and not target_required:
            if actual_lifetime != lifetime:
                fail("SCHEMA_GUACD_SOURCE_MISMATCH")
        elif (
            tag != target["tag"] or actual["image_id"] != target["image_id"]
            or actual["id"] == old["id"]
            or any(actual_lifetime[key] != lifetime[key] for key in (
                "entrypoint", "cmd", "stop_signal", "stop_timeout",
            ))
        ):
            fail("SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED")
        expected_mount = {
            "Type": "volume", "Source": volume["mountpoint"], "Destination": "/transfer",
            "RW": True, "Name": volume["name"],
        }
        volumes = json.loads(self.run(["volume", "inspect", volume["name"]]))
        if (
            [mount for mount in actual["mounts"] if mount["Destination"] == "/transfer"]
            != [expected_mount]
            or len(volumes) != 1 or volumes[0].get("Name") != volume["name"]
            or volumes[0].get("Mountpoint") != volume["mountpoint"]
            or volumes[0].get("CreatedAt") != volume["created_at"]
            or volumes[0].get("Driver") != volume["driver"] or volume["driver"] != "local"
        ):
            fail("SCHEMA_GUACD_TRANSFER_VOLUME_CHANGED")
        if self._stop_state(self.service("guacd")) != actual_lifetime:
            fail("SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED")

    def assert_objects(self, baseline, *, guacd_replacement=None, guacd_target_required=True):
        if guacd_replacement is not None and (
            not self.retains_gateway_schema or guacd_replacement != self.spec.get("guacd_replacement")
        ):
            fail("SCHEMA_GUACD_REPLACEMENT_UNBOUND")
        if self.paired and (
            set(baseline.get("data_objects", {})) != set(DATA)
            or set(baseline.get("data_lifetimes", {})) != set(DATA)
            or baseline["data_objects"]["app-mysql"] != self.spec["database"]
            or baseline["data_objects"]["gateway-db"] != self.spec["gateway"]["database"]
        ):
            fail("SCHEMA_DATA_IDENTITY_CHANGED")
        for role, identity in baseline["data_objects"].items():
            row = self.service(role)
            if role == "guacd" and guacd_replacement is not None:
                self._assert_guacd_replacement(
                    baseline, row, guacd_replacement, guacd_target_required
                )
                continue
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
        for role in self.writers:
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
                for r in self.writers
                if r != "proxmox-refresh-worker"
            }
        }

    def confirm_source_writers(self, baseline):
        for role in self.writers:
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
                for r in self.writers
                if r != "proxmox-refresh-worker"
            }
        }


class NativeGatewaySchemaTransition(NativeSchemaTransition):
    """Gateway's one-shot under the same parent plan and writer fence."""

    database_role = "gateway-db"
    database_name_key = "GATEWAY_MYSQL_DATABASE"
    database_user_key = "GATEWAY_MYSQL_USER"
    root_password_file = "/run/secrets/gateway_db_root_password"
    backup_file = "gateway.sql"
    migration_role = "gateway-migrate"

    def __init__(self, parent):
        self.parent = parent
        self.plan = parent.plan
        self.spec = parent.spec["gateway"]
        self.source_head = self.spec["source"]["head"]
        self.target_head = self.spec["target"]["head"]
        expected_source = FE010_GATEWAY_HEAD if parent.retains_gateway_schema else FE010_GATEWAY_SOURCE
        if (self.source_head, self.target_head) != (expected_source, FE010_GATEWAY_HEAD):
            fail("SCHEMA_GATEWAY_TRANSITION_NOT_BOUND")
        self.directory = parent.directory / "gateway"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.directory.chmod(0o700)
        self.docker = parent.docker
        self.runner = parent.runner
        self.values = parent.values

    @property
    def paired(self):
        return True

    @property
    def retained_rollback(self):
        return self.parent.retains_gateway_schema

    @property
    def quiescence_directory(self):
        return self.parent.directory

    def _target_rendered(self):
        return self.parent._target_rendered()

    def schema(self):
        head = self.sql("SELECT version_num FROM alembic_version;").decode().splitlines()
        if head not in ([FE010_GATEWAY_SOURCE], [FE010_GATEWAY_HEAD]):
            fail("SCHEMA_GATEWAY_STATE_UNEXPECTED")
        if head == [FE010_GATEWAY_HEAD]:
            self._validate_fe010_layout(
                ("gateway_collaborations", "gateway_collaboration_transports",
                 "gateway_collaboration_operations"),
                (("gateway_launches", "collaboration_tracking"),),
            )
        return {"head": head[0]}

    def data_projection_exclusions(self):
        if self.retained_rollback:
            return ""
        return (
            " AND TABLE_NAME NOT IN ('gateway_collaborations','gateway_collaboration_transports',"
            "'gateway_collaboration_operations')"
            " AND NOT (TABLE_NAME='gateway_launches' AND COLUMN_NAME='collaboration_tracking')"
        )

    def _dormant_outbox_rows(self):
        return self._history_rows(
            "status IS NULL OR BINARY status NOT IN ('DELIVERED','CANCELLED')", 65
        )

    def _delivered_predecessor(self, key):
        return self._history_rows(
            "BINARY event_key=" + _utf8_sql_literal(key) + " AND BINARY event_type='connect' "
            "AND BINARY status='DELIVERED'", 2, delivered=True,
        )

    def _history_rows(self, predicate, limit, *, delivered=False):
        # Keep the existing projection byte-for-byte stable for retained records.
        delivery = (
            "'delivered_idle',IF(delivered_at IS NOT NULL AND delivered_at>=created_at "
            "AND delivered_at<=UTC_TIMESTAMP(6) AND lease_owner IS NULL AND lease_expires_at IS NULL,1,0),"
            if delivered else ""
        )
        return self.sql(
            "SELECT HEX(JSON_OBJECT("
            "'event_id',LOWER(HEX(event_id)),'event_type',event_type,'event_key',event_key,"
            "'lease_id',LOWER(HEX(lease_id)),'launch_reference',launch_reference,"
            "'session_id',guacamole_session_id,'ticket_digest',ticket_digest,"
            "'browser_digest',browser_session_digest,'body',body,'body_sha256',body_sha256,"
            "'status',status,'attempts',attempts,'error_class',last_error_class,"
            "'error_code',last_error_code,'http_status',last_error_http_status,"
            "'predecessor',predecessor_key,'created_at',DATE_FORMAT(created_at,'%Y-%m-%dT%H:%i:%s.%fZ'),"
            + delivery + "'no_delivery_or_worker',IF(delivered_at IS NULL AND lease_owner IS NULL "
            "AND lease_expires_at IS NULL,1,0))) FROM gateway_event_outbox "
            f"WHERE {predicate} ORDER BY event_id LIMIT {limit};"
        )

    def _dormant_authorizations_closed(self, first, second):
        lease = _utf8_sql_literal(first["lease_id"].replace("-", ""))
        launch = _utf8_sql_literal(first["launch_reference"])
        connection = _utf8_sql_literal(first["connection_id"])
        session = _utf8_sql_literal(first["guacamole_session_id"])
        ticket = _utf8_sql_literal(first["ticket_digest"])
        browser = _utf8_sql_literal(first["browser_session_digest"])
        event_ids = ",".join("UNHEX(" + _utf8_sql_literal(event["event_id"].replace("-", "")) + ")"
                             for event in (first, second))
        facts = self.sql(
            "SELECT COUNT(*) FROM gateway_launches l "
            "JOIN gateway_browser_sessions b ON BINARY b.launch_reference=BINARY l.launch_reference "
            "AND b.lease_id=l.lease_id JOIN gateway_browser_tickets t ON t.session_id=b.id "
            "AND BINARY t.launch_reference=BINARY l.launch_reference "
            "WHERE l.lease_id=UNHEX(" + lease + ") AND BINARY l.launch_reference=" + launch +
            " AND BINARY l.connection_id=" + connection + " AND BINARY t.ticket_digest=" + ticket +
            " AND BINARY b.session_digest=" + browser +
            " AND BINARY l.state='REVOKED' AND l.expires_at<=UTC_TIMESTAMP(6)"
            " AND BINARY t.state='REVOKED' AND t.expires_at<=UTC_TIMESTAMP(6)"
            " AND (t.handoff_claim_expires_at IS NULL OR t.handoff_claim_expires_at<=UTC_TIMESTAMP(6))"
            " AND b.active=0 AND b.expires_at<=UTC_TIMESTAMP(6);"
            "SELECT COUNT(*) FROM gateway_event_outbox WHERE BINARY guacamole_session_id=" + session +
            " AND event_id NOT IN (" + event_ids + ");"
        )
        if facts.decode("ascii").splitlines() != ["1", "0"]:
            return False
        lease_id = "UNHEX(" + lease + ")"
        linked = "lease_id=" + lease_id + " OR BINARY launch_reference=" + launch
        tunnel = linked + " OR BINARY guacamole_session_id=" + session
        backend = [
            "SELECT COUNT(*) FROM workspace_leases WHERE id=" + lease_id,
            "SELECT COUNT(*) FROM workspace_lease_slots WHERE lease_id=" + lease_id,
            "SELECT COUNT(*) FROM remote_sessions WHERE " + tunnel +
            " OR connect_event_id IN (" + event_ids + ") OR disconnect_event_id IN (" + event_ids + ")",
            "SELECT COUNT(*) FROM guacamole_launch_intents WHERE " + linked,
            "SELECT COUNT(*) FROM guacamole_launch_claims WHERE " + linked,
            "SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE " + linked,
            "SELECT COUNT(*) FROM guacamole_event_receipts WHERE " + tunnel +
            " OR event_id IN (" + event_ids + ")",
        ]
        app_head = self.parent.sql("SELECT version_num FROM alembic_version;").decode("ascii").splitlines()
        if app_head in ([FE010_BACKEND_HEAD], [BACKEND_0029], [BACKEND_0030], [BACKEND_0031], [BACKEND_0032], [BACKEND_0033], [BACKEND_0034], [BACKEND_0035], [BACKEND_0036], [BACKEND_0037], [BACKEND_0038], [BACKEND_0039], [BACKEND_0040], [BACKEND_0041]):
            backend.append(
                "SELECT COUNT(*) FROM workspace_collaborations WHERE " + linked +
                " OR BINARY original_tunnel_id=" + session
            )
        elif app_head != [BACKEND_0027]:
            return False
        return self.parent.sql(";".join(backend) + ";").decode("ascii").splitlines() == ["0"] * len(backend)

    def _source_guacamole_db_idle(self, guacamole, guacd):
        replacement = getattr(self.parent, "spec", {}).get("guacd_replacement")
        if (
            not (getattr(self.parent, "retains_gateway_schema", False)
                 or getattr(self.parent, "retained_rollback", False)) or replacement is None
            or self.parent.identity(guacd) != replacement["source"]["object"]
            or guacd["Config"].get("Image") != replacement["source"]["tag"]
        ):
            return False
        guac_db = self.parent.service("guac-db")
        state = guac_db["State"]
        if (
            self.parent.identity(guac_db) != replacement["guac_db"]
            or state.get("Running") is not True or state.get("Status") != "running"
            or state.get("Paused") is not False or state.get("Restarting") is not False
            or state.get("OOMKilled") is not False
            or not _proc_guacamole_idle_except_jdbc(guacamole, guac_db)
        ):
            return False
        after = self.parent.inspect(guac_db["Id"])
        return (
            self._stop_state(after) == self._stop_state(guac_db)
            and _network_attachments(after) == _network_attachments(guac_db)
        )

    def _dormant_tunnel_retired(self, latest_event):
        try:
            guacamole = self.parent.service("guacamole")
            started = datetime.fromisoformat(guacamole["State"]["StartedAt"])
            if (started.tzinfo != timezone.utc or started > datetime.now(timezone.utc)
                    or (latest_event is not None and latest_event >= started)):
                return False
            guacd = self.parent.service("guacd")
            for row in (guacamole, guacd):
                state = row["State"]
                if state.get("Paused") or state.get("Restarting") or state.get("OOMKilled") is not False:
                    return False
                if state["Running"] is True:
                    if state["Status"] != "running":
                        return False
                    if not _proc_no_tcp_connections(state["Pid"]) and (
                        row is not guacamole or not self._source_guacamole_db_idle(guacamole, guacd)
                    ):
                        return False
                elif (
                    row is guacd or state["Running"] is not False or state["Status"] != "exited"
                    or state["Pid"] != 0 or state["ExitCode"] not in {0, 143}
                ):
                    return False
                after = self.parent.inspect(row["Id"])
                if (
                    self._stop_state(after) != self._stop_state(row)
                    or _network_attachments(after) != _network_attachments(row)
                ):
                    return False
        except (OSError, KeyError, TypeError, ValueError, ReleaseError):
            return False
        return True

    def _closed_history(self, body, event_ids, *, transfer=False, committed_disconnect=None):
        # Only a positively closed ordinary transport with the same credentials,
        # a terminal lease and a matching expired launch can replace the old
        # process-restart proof. Physical TCP quiescence is still mandatory.
        lit = _utf8_sql_literal
        lease = "UNHEX(" + lit(uuid.UUID(body["lease_id"]).hex) + ")"
        sid = lit(body["guacamole_session_id"])
        try:
            tunnel_id = uuid.UUID(body["guacamole_session_id"])
        except ValueError:
            return False
        if str(tunnel_id) != body["guacamole_session_id"]:
            return False
        transport = "UNHEX(" + lit(tunnel_id.hex) + ")"
        launch = lit(body["launch_reference"])
        ticket = lit(body["ticket_digest"])
        browser = lit(body["browser_session_digest"])
        events = ",".join("UNHEX(" + lit(uuid.UUID(e).hex) + ")" for e in event_ids)
        match = (
            "SELECT COUNT(*) FROM gateway_launches l "
            "JOIN gateway_browser_sessions b ON BINARY b.launch_reference=BINARY l.launch_reference "
            "AND b.lease_id=l.lease_id JOIN gateway_browser_tickets t ON t.session_id=b.id "
            "AND BINARY t.launch_reference=BINARY l.launch_reference "
            "JOIN gateway_collaboration_transports g ON BINARY g.launch_reference=BINARY l.launch_reference "
            "AND BINARY g.browser_ticket_digest=BINARY t.ticket_digest "
            "AND BINARY g.browser_session_digest=BINARY b.session_digest "
            f"WHERE l.lease_id={lease} AND BINARY l.launch_reference={launch} "
            f"AND BINARY t.ticket_digest={ticket} AND BINARY b.session_digest={browser} "
            f"AND g.id={transport} AND BINARY g.state='closed' AND BINARY g.source='ordinary' "
            "AND BINARY g.actor='owner' AND BINARY l.state='REVOKED' AND l.expires_at<=UTC_TIMESTAMP(6) "
            "AND BINARY t.state='REVOKED' AND t.expires_at<=UTC_TIMESTAMP(6) "
            "AND (t.handoff_claim_expires_at IS NULL OR t.handoff_claim_expires_at<=UTC_TIMESTAMP(6)) "
            "AND b.active=0 "
        )
        if committed_disconnect is None:
            match += "AND b.expires_at<=UTC_TIMESTAMP(6) "
        else:
            # revoke_launch atomically disables the browser and revokes tickets.
            # Its original browser expiry is unchanged. Only an acknowledged
            # closed session with no other grant paths may use this proof.
            match += (
                "AND b.expires_at IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM gateway_browser_sessions other_b "
                "WHERE (other_b.lease_id=l.lease_id OR BINARY other_b.launch_reference=BINARY l.launch_reference) "
                "AND other_b.id<>b.id) "
                "AND NOT EXISTS (SELECT 1 FROM gateway_browser_tickets other_t "
                "WHERE (other_t.session_id=b.id OR BINARY other_t.launch_reference=BINARY l.launch_reference) "
                "AND other_t.id<>t.id) "
                "AND NOT EXISTS (SELECT 1 FROM gateway_claims other_a "
                "WHERE (other_a.lease_id=l.lease_id OR BINARY other_a.launch_reference=BINARY l.launch_reference) "
                "AND other_a.authorization_id<>t.authorization_id) "
            )
        if transfer:
            tid = lit(body["transfer_id"])
            other = "SELECT COUNT(*) FROM gateway_event_outbox WHERE event_id NOT IN (" + events + (
                f") AND event_type='transfer' AND BINARY JSON_UNQUOTE(JSON_EXTRACT(body,'$.transfer_id'))={tid}"
            )
        else:
            match += " AND BINARY l.connection_id=" + lit(body["connection_id"])
            other = f"SELECT COUNT(*) FROM gateway_event_outbox WHERE BINARY guacamole_session_id={sid} AND event_id NOT IN ({events})"
        if self.sql(match + ";" + other + ";").splitlines() != [b"1", b"0"]:
            return False
        linked = f"lease_id={lease} AND BINARY launch_reference={launch}"
        checks = [
            f"SELECT COUNT(*) FROM workspace_leases WHERE id={lease} AND released_at IS NOT NULL "
            "AND BINARY status IN ('RELEASED','EXPIRED','FORCE_RELEASED')",
            f"SELECT COUNT(*) FROM guacamole_launch_intents WHERE {linked} AND BINARY status='EXPIRED'",
            f"SELECT COUNT(*) FROM guacamole_launch_claims WHERE BINARY launch_reference={launch} "
            f"AND (lease_id<>{lease} OR state IS NULL OR BINARY state<>'CANCELLED')",
            f"SELECT COUNT(*) FROM workspace_lease_slots WHERE lease_id={lease}",
            f"SELECT COUNT(*) FROM remote_sessions WHERE (lease_id={lease} OR BINARY launch_reference={launch} "
            f"OR BINARY guacamole_session_id={sid}) AND disconnected_at IS NULL",
            f"SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE (lease_id={lease} OR BINARY launch_reference={launch}) "
            "AND (status IS NULL OR BINARY status<>'SUCCEEDED')",
            f"SELECT COUNT(*) FROM workspace_collaborations WHERE (lease_id={lease} OR BINARY launch_reference={launch}) "
            "AND (active_parent_id IS NOT NULL OR BINARY state<>'closed')",
            f"SELECT COUNT(*) FROM file_transfer_records WHERE lease_id={lease} AND "
            "(status IS NULL OR BINARY status NOT IN ('COMPLETED','FAILED','CANCELLED'))",
        ]
        if committed_disconnect is not None:
            # A missing acknowledgement is not a rejection. Require the exact
            # committed CONNECT and DISCONNECT and their durable release witness.
            claim = self.sql(
                "SELECT LOWER(HEX(a.authorization_id)),LOWER(HEX(a.attempt_id)) "
                "FROM gateway_claims a JOIN gateway_browser_tickets t "
                "ON t.authorization_id=a.authorization_id AND t.attempt_id=a.attempt_id "
                "AND BINARY t.operation=BINARY a.operation AND BINARY t.launch_reference=BINARY a.launch_reference "
                "JOIN gateway_collaboration_transports g ON BINARY g.browser_ticket_digest=BINARY t.ticket_digest "
                f"WHERE a.lease_id={lease} AND BINARY a.launch_reference={launch} "
                f"AND BINARY t.ticket_digest={ticket} AND BINARY a.browser_session_digest={browser} "
                "AND BINARY a.operation='INITIAL_REDEEM' AND BINARY a.state='COMMITTED' "
                "AND a.expires_at<=UTC_TIMESTAMP(6) "
                f"AND g.id={transport} AND g.collaboration_id IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM gateway_collaborations "
                f"WHERE lease_id={lease} OR BINARY launch_reference={launch} OR original_tunnel_id={transport});"
            ).splitlines()
            if len(claim) != 1 or not re.fullmatch(rb"[0-9a-f]{32}\t[0-9a-f]{32}", claim[0]):
                return False
            authorization, attempt = claim[0].decode("ascii").split("\t")
            checks.extend([
                f"SELECT COUNT(*) FROM remote_sessions WHERE BINARY guacamole_session_id={sid} "
                f"OR connect_event_id IN ({events}) OR disconnect_event_id IN ({events})",
                f"SELECT COUNT(*) FROM guacamole_event_receipts WHERE BINARY guacamole_session_id={sid} "
                f"OR event_id IN ({events})",
                f"SELECT COUNT(*) FROM workspace_collaborations WHERE lease_id={lease} "
                f"OR BINARY launch_reference={launch} OR BINARY original_tunnel_id={sid}",
                self._committed_session_query(body, committed_disconnect, authorization, attempt),
            ])
            expected = [b"1", b"1"] + [b"0"] * (len(checks)-6) + [b"1", b"2", b"0", b"1"]
            return self.parent.sql(";".join(checks) + ";").splitlines() == expected
        checks.extend([
            f"SELECT COUNT(*) FROM remote_sessions WHERE connect_event_id IN ({events}) OR disconnect_event_id IN ({events})",
            f"SELECT COUNT(*) FROM guacamole_event_receipts WHERE event_id IN ({events})",
        ])
        if transfer:
            checks.extend([
                f"SELECT COUNT(*) FROM file_transfer_records WHERE transfer_id={tid}",
                f"SELECT COUNT(*) FROM remote_sessions WHERE {linked} AND BINARY guacamole_session_id={sid} "
                "AND disconnected_at IS NOT NULL",
            ])
        else:
            checks.extend([
                f"SELECT COUNT(*) FROM remote_sessions WHERE BINARY guacamole_session_id={sid}",
                f"SELECT COUNT(*) FROM guacamole_event_receipts WHERE BINARY guacamole_session_id={sid}",
            ])
        expected = [b"1", b"1"] + [b"0"] * (len(checks)-2)
        if transfer:
            expected[-1] = b"1"
        return self.parent.sql(";".join(checks) + ";").splitlines() == expected

    @staticmethod
    def _committed_session_query(connect, disconnect, authorization, attempt):
        lit = _utf8_sql_literal
        where = [
            "s.lease_id=UNHEX(" + lit(uuid.UUID(connect["lease_id"]).hex) + ")",
            "s.disconnected_at>=s.connected_at", "l.released_at>=s.disconnected_at",
            "s.release_generation=l.release_generation", "l.release_generation>0",
            "d.accepted_release_generation=l.release_generation", "d.witness_recorded_at=s.disconnected_at",
            "CHAR_LENGTH(l.release_binding_fingerprint)=64",
            "BINARY s.release_binding_fingerprint=BINARY l.release_binding_fingerprint",
            "BINARY i.connection_id=BINARY s.connection_id", "BINARY i.status='EXPIRED'",
            "i.expires_at<=UTC_TIMESTAMP(6)", "a.id=UNHEX(" + lit(authorization) + ")",
            "a.redeem_attempt_id=UNHEX(" + lit(attempt) + ")",
            "BINARY a.browser_session_digest=BINARY s.browser_session_digest",
            "BINARY a.state='CANCELLED'", "BINARY a.operation='INITIAL_REDEEM'",
            "a.claim_expires_at<=UTC_TIMESTAMP(6)",
            "v.required_for_release=1", "BINARY v.status='SUCCEEDED'", "v.delivered_at IS NOT NULL",
            "v.lease_owner IS NULL", "v.lease_expires_at IS NULL",
            "s.disconnect_reason IS NULL" if disconnect["disconnect_reason"] is None
            else "BINARY s.disconnect_reason=" + lit(disconnect["disconnect_reason"]),
        ]
        for field in ("connection_id", "launch_reference", "guacamole_session_id",
                      "ticket_digest", "browser_session_digest"):
            where.append(f"BINARY s.{field}=" + lit(connect[field]))
        for alias, body in (("c", connect), ("d", disconnect)):
            payload = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            kind = body["event_type"]
            where.extend([
                f"{alias}.event_id=UNHEX(" + lit(uuid.UUID(body["event_id"]).hex) + ")",
                f"{alias}.lease_id=s.lease_id", f"{alias}.remote_session_id=s.id",
                f"BINARY {alias}.event_type=" + lit(kind),
                f"BINARY {alias}.result_code=" + lit("GUACAMOLE_" + kind + "_RECORDED"),
                f"BINARY {alias}.payload_sha256=" + lit(sha256(payload.encode())),
                f"BINARY {alias}.canonicalization_version='v1'", f"BINARY {alias}.status='COMMITTED'",
                f"{alias}.result_http_status=200", f"{alias}.committed_at IS NOT NULL",
            ])
            for field in ("connection_id", "launch_reference", "guacamole_session_id",
                          "ticket_digest", "browser_session_digest"):
                where.append(f"BINARY {alias}.{field}=BINARY s.{field}")
        return (
            "SELECT COUNT(*) FROM remote_sessions s JOIN workspace_leases l ON l.id=s.lease_id "
            "JOIN guacamole_launch_claims a ON a.lease_id=s.lease_id "
            "AND BINARY a.launch_reference=BINARY s.launch_reference "
            "JOIN guacamole_launch_intents i ON i.lease_id=s.lease_id "
            "AND BINARY i.launch_reference=BINARY s.launch_reference "
            "JOIN guacamole_event_receipts c ON c.event_id=s.connect_event_id "
            "JOIN guacamole_event_receipts d ON d.event_id=s.disconnect_event_id "
            "JOIN guacamole_revoke_outbox v ON v.lease_id=l.id AND v.release_generation=l.release_generation "
            "AND BINARY v.launch_reference=BINARY s.launch_reference WHERE " + " AND ".join(where)
        )

    def _prove_retained_history(self, count):
        parent = getattr(self, "parent", None)
        # 0039 adds nullable metadata, 0040 only new power tables. The Gateway
        # and existing receipt/lease/transfer contracts are unchanged.
        source = getattr(parent, "source_head", BACKEND_0038)
        target = getattr(parent, "target_head", source)
        retained = getattr(parent, "retained_rollback", False) and source == target
        additive = (
            (source, target) in {(BACKEND_0038, BACKEND_0039), (BACKEND_0039, BACKEND_0040), (BACKEND_0040, BACKEND_0041)}
            and getattr(parent, "spec", {}).get("mode") == "app_upgrade"
            and getattr(parent, "retains_gateway_schema", False)
        )
        if count > 64 or source not in {BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041} or not (retained or additive):
            return False
        actual = parent.sql("SELECT version_num FROM alembic_version;").splitlines()
        if actual not in ([source.encode()], [target.encode()]):
            return False
        raw = self._dormant_outbox_rows()
        groups = _historical_groups(raw, count)
        if groups is None:
            return False
        pairs, transfers, disconnects = groups
        predecessors = {}
        if disconnects and source not in {BACKEND_0039, BACKEND_0040, BACKEND_0041}:
            return False
        for key, line in disconnects:
            previous = self._delivered_predecessor(key)
            if len(previous.splitlines()) != 1 or key in predecessors:
                return False
            pair = _v1_pair(previous.rstrip(b"\n") + b"\n" + line, committed=True)
            if pair is None:
                return False
            first, second, _ = pair
            if not self._closed_history(
                first, [first["event_id"], second["event_id"]], committed_disconnect=second
            ):
                return False
            predecessors[key] = previous
        restart_after = None
        for first, second, latest in pairs:
            if self._dormant_authorizations_closed(first, second):
                restart_after = max(restart_after or latest, latest)
            elif not self._closed_history(first, [first["event_id"], second["event_id"]]):
                return False
        for row in transfers:
            body = json.loads(row["body"])
            body.update(ticket_digest=row["ticket_digest"], browser_session_digest=row["browser_digest"])
            if not self._closed_history(body, [row["event_id"]], transfer=True):
                return False
        return (
            self._dormant_tunnel_retired(restart_after)
            and all(self._delivered_predecessor(key) == prev for key, prev in predecessors.items())
            and sorted(raw.splitlines()) == sorted(self._dormant_outbox_rows().splitlines())
        )


    def _prove_dormant_outbox_pair(self):
        raw = self._dormant_outbox_rows()
        proof = _dormant_v1_pair(raw)
        if proof is None:
            return False
        first, second, latest_event = proof
        return (
            self._dormant_authorizations_closed(first, second)
            and self._dormant_tunnel_retired(latest_event)
            and sorted(self._dormant_outbox_rows().splitlines()) == sorted(raw.splitlines())
        )

    def assert_no_activity(self):
        queries = [
            "SELECT COUNT(*) FROM gateway_event_outbox WHERE status IS NULL OR BINARY status NOT IN ('DELIVERED','CANCELLED')",
            "SELECT COUNT(*) FROM gateway_launches WHERE state IS NULL OR BINARY state NOT IN ('ISSUED','REVOKED','EXPIRED') OR (BINARY state='ISSUED' AND (expires_at IS NULL OR expires_at>UTC_TIMESTAMP(6)))",
            "SELECT COUNT(*) FROM gateway_browser_sessions WHERE active IS NULL OR active NOT IN (0,1) OR (active=1 AND (expires_at IS NULL OR expires_at>UTC_TIMESTAMP(6)))",
            "SELECT COUNT(*) FROM gateway_browser_tickets WHERE state IS NULL OR BINARY state NOT IN ('PENDING','READY','CONSUMING','CONSUMED','REVOKED','EXPIRED') OR (BINARY state IN ('PENDING','READY','CONSUMING','CONSUMED') AND (expires_at IS NULL OR expires_at>UTC_TIMESTAMP(6)))",
            "SELECT COUNT(*) FROM gateway_claims WHERE state IS NULL OR BINARY state NOT IN ('AUTHORIZED','COMMITTED','CONSUMED','CANCELLED') OR (BINARY state IN ('AUTHORIZED','COMMITTED','CONSUMED') AND (expires_at IS NULL OR expires_at>UTC_TIMESTAMP(6)))",
            "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_mysql_thread_id<>CONNECTION_ID()",
        ]
        current_schema = self.schema()["head"] == FE010_GATEWAY_HEAD
        if current_schema:
            queries.extend([
                "SELECT COUNT(*) FROM gateway_collaborations WHERE BINARY state<>'closed' OR desktop_retired<>1 OR witness_id IS NULL OR witness_delivered<>1",
                "SELECT COUNT(*) FROM gateway_collaboration_transports WHERE BINARY state NOT IN ('closed','never_opened')",
            ])
        counts = self.sql(";".join(queries) + ";").decode().splitlines()
        if len(counts) != len(queries) or counts[1:] != ["0"] * (len(queries) - 1):
            fail("SCHEMA_GATEWAY_WRITER_ACTIVITY_PRESENT")
        if counts[0] == "0":
            return
        if counts[0] == "2" and self._prove_dormant_outbox_pair():
            return
        if (not current_schema or not re.fullmatch(r"[1-9][0-9]?", counts[0])
                or not self._prove_retained_history(int(counts[0]))
                or self.sql(";".join(queries) + ";").decode().splitlines() != counts):
            fail("SCHEMA_GATEWAY_WRITER_ACTIVITY_PRESENT")
