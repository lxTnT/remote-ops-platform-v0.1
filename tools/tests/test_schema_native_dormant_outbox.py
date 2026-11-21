"""The paired drain may recognize only a fully retired, denied v1 event pair."""

import json
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.core import ReleaseError, sha256
from runtime_release.schema_native import (
    FE010_GATEWAY_SOURCE,
    NativeGatewaySchemaTransition,
    NativeSchemaTransition,
    _dormant_v1_pair,
    _tcp_table_idle,
)
from runtime_release.schema_versions import BACKEND_0027


@pytest.mark.parametrize("state", ["01", "02", "03", "04", "05", "07", "08", "09", "0B", "0C", "FE"])
def test_physical_idleness_rejects_owned_or_unknown_socket_states(state):
    header = "sl local_address rem_address st tx_queue rx_queue"
    assert not _tcp_table_idle(f"{header}\n0: 0100007F:12D6 0200007F:4321 {state}")


def test_physical_idleness_accepts_only_listen_and_time_wait():
    header = "sl local_address remote_address st tx_queue rx_queue"
    assert _tcp_table_idle(header)
    assert _tcp_table_idle(f"{header}\n0: 0100007F:12D6 00000000:0000 0A\n"
                           "1: 0100007F:12D6 0200007F:4321 06")
    assert not _tcp_table_idle("")


def rows():
    event_rows = []
    canonical = {
        "canonicalization_version": "v1",
        "lease_id": str(UUID(int=1)),
        "connection_id": "fixture-connection",
        "launch_reference": "fixture-launch-'",
        "guacamole_session_id": "fixture-tunnel",
        "ticket_digest": "a" * 64,
        "browser_session_digest": "b" * 64,
    }
    for i, kind in enumerate(("connect", "disconnect")):
        body = {**canonical, "event_type": kind.upper(), "event_id": str(UUID(int=i + 2))}
        if i:
            body["disconnect_reason"] = "fixture-closed"
        text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        event_rows.append({
            "event_id": UUID(body["event_id"]).hex, "event_type": kind,
            "event_key": f"{kind}|{body['lease_id']}|{body['launch_reference']}|{body['guacamole_session_id']}",
            "lease_id": UUID(body["lease_id"]).hex,
            "launch_reference": body["launch_reference"], "session_id": body["guacamole_session_id"],
            "ticket_digest": body["ticket_digest"], "browser_digest": body["browser_session_digest"],
            "body": text, "body_sha256": sha256(text.encode()),
            "status": "READY" if i else "DEAD_LETTER", "attempts": 0 if i else 1,
            "error_class": None if i else "REMOTE_EVENT_UNAUTHORIZED",
            "error_code": None if i else "REMOTE_EVENT_UNAUTHORIZED", "http_status": None,
            "predecessor": event_rows[0]["event_key"] if i else None,
            "created_at": f"2026-01-01T00:00:0{i}.000001Z",
            "no_delivery_or_worker": 1,
        })
    return event_rows


def encoded(items):
    return b"\n".join(json.dumps(row).encode().hex().encode() for row in items)


@pytest.mark.parametrize("http_status", [None, 401, 403])
def test_recognizes_exact_denied_pair(http_status):
    items = rows()
    items[0]["http_status"] = http_status
    first, second, latest = _dormant_v1_pair(encoded(items))
    assert first["event_type"] == "CONNECT" and second["event_type"] == "DISCONNECT"
    assert latest.tzinfo == timezone.utc


@pytest.mark.parametrize(("index", "field", "value"), [
    (0, "attempts", 2),
    (0, "error_class", "REMOTE_EVENT_TIMEOUT"),
    (0, "error_code", "EVENT_STATE_UNKNOWN"),
    (0, "http_status", 503),
    (0, "body_sha256", "d" * 64),
    (0, "created_at", "2026-01-01T00:00:01.000002Z"),
    (1, "status", "MANUAL_HOLD"),
    (1, "attempts", 1),
    (1, "predEcessor", "unexpected"),
    (1, "predecessor", "other-event"),
    (1, "no_delivery_or_worker", 0),
    (1, "browser_digest", "f" * 64),
])
def test_rejects_nonmatching_or_ambiguous_rows(index, field, value):
    items = rows()
    items[index][field] = value
    if field == "predEcessor":
        del items[index]["predecessor"]
    assert _dormant_v1_pair(encoded(items)) is None


def test_individually_valid_rows_with_another_tunnel_do_not_match():
    items = rows()
    body = json.loads(items[1]["body"])
    body["guacamole_session_id"] = "other-tunnel"
    items[1]["session_id"] = "other-tunnel"
    items[1]["event_key"] = items[1]["event_key"].replace("fixture-tunnel", "other-tunnel")
    items[1]["body"] = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    items[1]["body_sha256"] = sha256(items[1]["body"].encode())
    assert _dormant_v1_pair(encoded(items)) is None
    assert _dormant_v1_pair(encoded([*rows(), rows()[0]])) is None


def test_gateway_still_blocks_every_other_unsettled_event_or_live_fact(monkeypatch):
    gateway = object.__new__(NativeGatewaySchemaTransition)
    monkeypatch.setattr(gateway, "schema", lambda: {"head": FE010_GATEWAY_SOURCE})
    state = {"counts": b"2\n0\n0\n0\n0\n0\n", "proof": True}
    monkeypatch.setattr(gateway, "sql", lambda _: state["counts"])
    monkeypatch.setattr(gateway, "_prove_dormant_outbox_pair", lambda: state["proof"])
    gateway.assert_no_activity()
    for counts, proof in (
        (b"2\n0\n0\n0\n0\n0\n", False),
        (b"3\n0\n0\n0\n0\n0\n", True),
        (b"2\n0\n0\n0\n1\n0\n", True),
    ):
        state.update(counts=counts, proof=proof)
        with pytest.raises(ReleaseError, match="SCHEMA_GATEWAY_WRITER_ACTIVITY_PRESENT"):
            gateway.assert_no_activity()


def test_both_application_receipts_and_authorization_rows_are_checked(monkeypatch):
    gateway = object.__new__(NativeGatewaySchemaTransition)
    state = {"auth": b"1\n0\n", "app": b"0\n" * 7}

    def app_sql(query):
        if query == "SELECT version_num FROM alembic_version;":
            return (BACKEND_0027 + "\n").encode()
        assert "guacamole_event_receipts" in query and "remote_sessions" in query
        assert "workspace_lease_slots" in query and "guacamole_launch_claims" in query
        assert "fixture-launch-'" not in query
        return state["app"]

    def gateway_sql(query):
        assert query.count("'REVOKED'") == 2 and "b.active=0" in query
        assert "fixture-launch-'" not in query
        assert "AND event_id NOT IN" in query
        return state["auth"]

    gateway.parent = SimpleNamespace(sql=app_sql)
    monkeypatch.setattr(gateway, "sql", gateway_sql)
    first, second, _ = _dormant_v1_pair(encoded(rows()))
    assert gateway._dormant_authorizations_closed(first, second)
    state["app"] = b"0\n" * 6 + b"1\n"
    assert not gateway._dormant_authorizations_closed(first, second)
    state.update(app=b"0\n" * 7, auth=b"0\n0\n")
    assert not gateway._dormant_authorizations_closed(first, second)


def test_both_physical_namespaces_start_epoch_and_runtime_readback_are_required(monkeypatch):
    gateway = object.__new__(NativeGatewaySchemaTransition)
    objects = {}
    for i, role in enumerate(("guacamole", "guacd")):
        objects[role] = {
            "Id": role, "Image": "fixture-image", "Config": {},
            "State": {"Running": True, "Status": "running", "Pid": 20 + i,
                      "OOMKilled": False, "StartedAt": "2026-02-01T00:00:00Z"},
        }
    gateway.parent = SimpleNamespace(service=lambda role: objects[role],
                                     inspect=lambda cid: deepcopy(objects[cid]))
    latest = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr("runtime_release.schema_native._proc_no_tcp_connections", lambda pid: pid in {20, 21})
    assert gateway._dormant_tunnel_retired(latest)
    monkeypatch.setattr("runtime_release.schema_native._proc_no_tcp_connections", lambda pid: pid == 21)
    assert not gateway._dormant_tunnel_retired(latest)
    objects["guacamole"]["State"].update(Running=False, Status="exited", Pid=0, ExitCode=0)
    assert gateway._dormant_tunnel_retired(latest)
    objects["guacamole"]["State"]["StartedAt"] = "2025-02-01T00:00:00Z"
    assert not gateway._dormant_tunnel_retired(latest)


@pytest.mark.parametrize(("change", "retired"), (
    ("none", True), ("other-mode", False), ("unplanned-guacd", False),
    ("other-peer", False), ("not-established", False), ("not-mirrored", False),
    ("guacd-peer", False), ("db-restarted", False), ("db-network-drift", False),
))
def test_historical_idle_proof_accepts_only_mirrored_jdbc_on_bound_source(
    monkeypatch, change, retired,
):
    gateway = object.__new__(NativeGatewaySchemaTransition)
    objects = {}
    for i, role in enumerate(("guacamole", "guacd", "guac-db")):
        objects[role] = {
            "Id": role, "Image": "fixture-image", "Config": {"Image": f"fixture-{role}"},
            "State": {
                "Running": True, "Status": "running", "Pid": 20 + i,
                "OOMKilled": False, "Paused": False, "Restarting": False,
                "StartedAt": "2026-02-01T00:00:00Z",
            },
            "NetworkSettings": {"Networks": {
                "fixture-network": {"NetworkID": "f" * 64, "IPAddress": f"172.18.1.{2 + i // 2}"}
            }},
        }
    replacement = {
        "source": {
            "object": NativeSchemaTransition.identity(objects["guacd"]),
            "tag": "fixture-guacd",
        },
        "guac_db": NativeSchemaTransition.identity(objects["guac-db"]),
    }
    header = "sl local_address rem_address st tx_queue rx_queue\n"
    guac = header + (
        "0: 0000000000000000FFFF0000020112AC:A7F8 "
        "0000000000000000FFFF0000030112AC:0CEA 01\n"
        "1: 0000000000000000FFFF0000020112AC:A7F9 "
        "0000000000000000FFFF0000030112AC:0CEA 01\n"
    )
    db = header + (
        "0: 030112AC:0CEA 020112AC:A7F8 01\n"
        "1: 030112AC:0CEA 020112AC:A7F9 01\n"
    )
    if change == "unplanned-guacd":
        objects["guacd"]["Image"] = "unplanned-image"
    if change == "other-peer":
        guac = guac.replace("030112AC:0CEA", "040112AC:0CEA")
    if change == "not-established":
        guac = guac.replace("0CEA 01", "0CEA 08")
    if change == "not-mirrored":
        db = header
    if change == "db-network-drift":
        objects["guac-db"]["NetworkSettings"]["Networks"]["fixture-network"]["NetworkID"] = "e" * 64
    table_by_pid = {
        20: ("net:[20]", (header, guac)),
        21: ("net:[21]", (header, guac if change == "guacd-peer" else header)),
        22: ("net:[22]", (db, header)),
    }

    def inspect(cid):
        captured = deepcopy(objects[cid])
        if change == "db-restarted" and cid == "guac-db":
            captured["State"]["Pid"] = 90
        return captured

    gateway.parent = SimpleNamespace(
        spec={"guacd_replacement": replacement}, retained_rollback=change != "other-mode",
        identity=NativeSchemaTransition.identity, service=lambda role: deepcopy(objects[role]),
        inspect=inspect,
    )
    monkeypatch.setattr("runtime_release.schema_native._proc_tcp_tables", table_by_pid.get)
    assert gateway._dormant_tunnel_retired(datetime(2026, 1, 1, tzinfo=timezone.utc)) is retired
