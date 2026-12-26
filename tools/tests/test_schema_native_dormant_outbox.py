"""The paired drain may recognize only a fully retired, denied v1 event pair."""

import json
import re
import sqlite3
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


@pytest.mark.parametrize("busy", ["vm_network_waits", "vm_asset_networks"])
def test_unfinished_network_activity_blocks_same_schema_cutover(busy):
    from runtime_release.schema_versions import BACKEND_0041

    transition = object.__new__(NativeSchemaTransition)
    transition.source_head = transition.target_head = BACKEND_0041

    def sql(command):
        return b"".join(b"1\n" if busy in q else b"0\n" for q in command.split(";") if q)

    transition.sql = sql
    with pytest.raises(ReleaseError, match="SCHEMA_WRITER_ACTIVITY_PRESENT"):
        transition.assert_no_activity()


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


def rejected_start():
    row = rows()[0]
    tunnel = str(UUID(int=21))
    body = {
        "guacamole_session_id": tunnel,
        "direction": "UPLOAD",
        "lease_id": str(UUID(int=1)),
        "launch_reference": row["launch_reference"],
        "reason_code": "TRANSFER_STARTED",
        "status": "STARTED",
        "transfer_id": "fixture-1",
        "byte_count": 0,
        "file_name_digest": "e" * 64,
        "extension": "txt",
    }
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    reason = "COLLABORATION_TRANSFER_START_REJECTED"
    row.update(
        event_id=UUID(int=4).hex,
        session_id=tunnel,
        event_type="transfer",
        event_key=f"transfer-v2|{tunnel}|fixture-1|STARTED",
        body=text,
        body_sha256=sha256(text.encode()),
        error_class=reason,
        error_code=reason,
    )
    return row


def test_all_history_must_be_proven_without_rewriting_rows():
    from runtime_release.schema_native import _historical_groups

    items = [rows()[1], rejected_start(), rows()[0]]
    raw = encoded(items)
    pairs, transfers, disconnects = _historical_groups(raw, 3)
    assert not disconnects
    assert len(pairs) == 1 and transfers == [items[1]]
    assert _historical_groups(raw, 4) is None
    assert _historical_groups(encoded(items[:2]), 2) is None
    assert _historical_groups(encoded(items + [items[1]]), 4) is None
    assert _historical_groups(raw, 65) is None
    assert _historical_groups(b"invalid", 1) is None


def committed_rows():
    first, second = rows()
    first.update(status="DELIVERED", error_class=None, error_code=None,
                 no_delivery_or_worker=0, delivered_idle=1)
    second.update(status="DEAD_LETTER", attempts=1, error_class="CONTROL_API_UNAVAILABLE",
                  error_code="CONTROL_API_UNAVAILABLE")
    for item in (first, second):
        item["session_id"] = str(UUID(int=13))
        for field in ("body", "event_key"):
            item[field] = item[field].replace("fixture-tunnel", item["session_id"])
        item["body_sha256"] = sha256(item["body"].encode())
    second["predecessor"] = first["event_key"]
    return first, second


def _mixed_history():
    """Three denied pairs, four rejected transfers and a committed disconnect."""
    delivered, disconnect = committed_rows()
    history = [disconnect]
    for i in range(3):
        denied = rows()
        for j, item in enumerate(denied):
            body = json.loads(item["body"])
            body["event_id"] = str(UUID(int=100 + 2 * i + j))
            body["guacamole_session_id"] = str(UUID(int=200 + i))
            body["lease_id"] = str(UUID(int=300 + i))
            body["launch_reference"] = f"fixture-launch-{i}"
            item.update(
                event_id=UUID(body["event_id"]).hex,
                session_id=body["guacamole_session_id"],
                lease_id=UUID(body["lease_id"]).hex,
                launch_reference=body["launch_reference"],
                event_key="|".join((item["event_type"], body["lease_id"],
                                    body["launch_reference"], body["guacamole_session_id"])),
                body=json.dumps(body, sort_keys=True, separators=(",", ":")),
            )
            item["body_sha256"] = sha256(item["body"].encode())
        denied[1]["predecessor"] = denied[0]["event_key"]
        history.extend(denied)
    for i in range(4):
        item = rejected_start()
        transfer_id = f"transfer-{i}"
        body = json.loads(item["body"])
        body["transfer_id"] = transfer_id
        item["event_id"] = UUID(int=400 + i).hex
        item["event_key"] = f"transfer-v2|{item['session_id']}|{transfer_id}|STARTED"
        item["body"] = json.dumps(body, sort_keys=True, separators=(",", ":"))
        item["body_sha256"] = sha256(item["body"].encode())
        history.append(item)
    return encoded([delivered]), encoded(history)


@pytest.mark.parametrize("mode,actual", [
    ("app_upgrade", "20261222_0039"),
    ("app_upgrade", "20261224_0040"),
    ("retained_rollback", "20261224_0040"),
])
def test_capacity_cutover_requires_all_eleven_history_records(mode, actual, monkeypatch):
    from runtime_release.schema_native import BACKEND_0039, BACKEND_0040, FE010_GATEWAY_HEAD

    delivered, history = _mixed_history()
    gateway = object.__new__(NativeGatewaySchemaTransition)
    retained = mode == "retained_rollback"
    gateway.parent = SimpleNamespace(
        retained_rollback=retained, retains_gateway_schema=True,
        source_head=BACKEND_0040 if retained else BACKEND_0039, target_head=BACKEND_0040,
        sql=lambda statement: actual.encode(), spec={"mode": mode},
    )
    checks = []
    flags = {"fail_at": None}

    def verify(kind):
        checks.append(kind)
        return len(checks) != flags["fail_at"]

    def check_closed(body, ids, **kwargs):
        if kwargs.get("committed_disconnect"):
            return verify("disconnect")
        assert kwargs["transfer"]
        return verify("transfer")

    def gateway_counts(query):
        assert "gateway_collaboration_transports" in query
        return b"11\n" + b"0\n" * 7

    monkeypatch.setattr(gateway, "sql", gateway_counts)
    monkeypatch.setattr(gateway, "schema", lambda: {"head": FE010_GATEWAY_HEAD})
    monkeypatch.setattr(gateway, "_delivered_predecessor", lambda _: delivered)
    monkeypatch.setattr(gateway, "_dormant_outbox_rows", lambda: history)
    monkeypatch.setattr(gateway, "_dormant_authorizations_closed", lambda *_: verify("pair"))
    monkeypatch.setattr(gateway, "_closed_history", check_closed)
    monkeypatch.setattr(gateway, "_dormant_tunnel_retired", lambda _: verify("physical"))
    gateway.assert_no_activity()
    assert checks == ["disconnect"] + ["pair"] * 3 + ["transfer"] * 4 + ["physical"]
    for pos in (1, 5, 8, 9):
        checks.clear()
        flags["fail_at"] = pos
        with pytest.raises(ReleaseError, match="SCHEMA_GATEWAY_WRITER_ACTIVITY_PRESENT"):
            gateway.assert_no_activity()
    flags["fail_at"] = None
    changed = iter([history, b"\n".join(history.splitlines()[:-1])])
    monkeypatch.setattr(gateway, "_dormant_outbox_rows", lambda: next(changed))
    with pytest.raises(ReleaseError, match="SCHEMA_GATEWAY_WRITER_ACTIVITY_PRESENT"):
        gateway.assert_no_activity()


@pytest.mark.parametrize(("index", "field", "value"), [
    (0, "status", "CANCELLED"), (0, "delivered_idle", 0), (0, "attempts", 2),
    (0, "error_code", "CONTROL_API_UNAVAILABLE"), (0, "body_sha256", "a" * 64),
    (1, "no_delivery_or_worker", 0), (1, "predecessor", "unknown"),
    (1, "attempts", 0), (1, "status", "READY"), (1, "http_status", 409),
    (1, "error_class", "REMOTE_EVENT_UNAUTHORIZED"), (1, "error_code", "UNKNOWN"),
    (1, "ticket_digest", "d" * 64), (1, "body_sha256", "d" * 64),
])
def test_disconnect_requires_exact_delivery_and_canonical_payloads(index, field, value):
    from runtime_release.schema_native import _v1_pair

    pair = committed_rows()
    assert _v1_pair(encoded(pair), committed=True)
    assert _dormant_v1_pair(encoded(pair)) is None
    pair[index][field] = value
    assert _v1_pair(encoded(pair), committed=True) is None


def test_disconnect_requires_terminal_proof_and_unchanged_predecessor(monkeypatch):
    from runtime_release.schema_native import BACKEND_0038, BACKEND_0039, BACKEND_0040

    first, second = committed_rows()
    g = object.__new__(NativeGatewaySchemaTransition)
    expected = [1, 1] + [0] * 6 + [1, 2, 0, 1]
    flags = {"physical": True, "auth": [1, 0], "app": expected,
             "claim": b"0" * 32 + b"\t" + b"1" * 32}

    def app_sql(query):
        if query.startswith("SELECT version_num"):
            return g.parent.source_head.encode()
        assert "d.accepted_release_generation=l.release_generation" in query
        assert "s.disconnect_event_id" in query and "v.required_for_release=1" in query
        assert all(part.startswith("SELECT ") for part in query.split(";") if part)
        return "\n".join(map(str, flags["app"])).encode()

    def gw_sql(query):
        if "gateway_claims a" in query:
            assert "t.authorization_id=a.authorization_id" in query
            assert "g.collaboration_id IS NULL" in query and "NOT EXISTS" in query
            return flags["claim"]
        assert "BINARY g.state='closed'" in query and "b.active=0" in query
        assert "BINARY l.state='REVOKED'" in query and "BINARY g.source='ordinary'" in query
        return "\n".join(map(str, flags["auth"])).encode()

    g.parent = SimpleNamespace(retained_rollback=True, sql=app_sql, source_head=BACKEND_0039)
    monkeypatch.setattr(g, "sql", gw_sql)
    monkeypatch.setattr(g, "_dormant_outbox_rows", lambda: encoded([second]))
    monkeypatch.setattr(g, "_dormant_tunnel_retired", lambda _: flags["physical"])

    def verify(pre=encoded([first]), post=encoded([first])):
        answers = iter([pre, post])
        monkeypatch.setattr(g, "_delivered_predecessor", lambda key: next(answers))
        return g._prove_retained_history(1)

    assert verify()
    assert not verify(pre=b"")
    assert not verify(pre=encoded([first, first]))
    assert not verify(post=b"")
    for bad in (b"", b"0\t1", flags["claim"] + b"\n" + flags["claim"]):
        assert not verify_with_bad_claim(verify, flags, bad)
    for i in range(len(expected)):
        flags["app"] = expected.copy()
        flags["app"][i] += 1
        assert not verify()
    flags["app"] = expected
    for name, bad in (("physical", False), ("auth", [0, 0]), ("auth", [1, 1])):
        original = flags[name]
        flags[name] = bad
        assert not verify()
        flags[name] = original
    g.parent.source_head = BACKEND_0038
    assert not verify()
    g.parent.retained_rollback = False
    g.parent.target_head = BACKEND_0039
    g.parent.retains_gateway_schema = True
    g.parent.spec = {"mode": "app_upgrade"}
    assert not verify()
    g.parent.target_head = BACKEND_0040
    assert not verify()
    g.parent.source_head = BACKEND_0039
    assert verify()
    flags["physical"] = False
    assert not verify()
    flags["physical"] = True
    g.parent.source_head = BACKEND_0040
    g.parent.retained_rollback = True
    g.parent.spec = {"mode": "retained_rollback"}
    assert verify()
    assert not verify(post=b"")


def verify_with_bad_claim(verify, flags, bad):
    old, flags["claim"] = flags["claim"], bad
    try:
        return verify()
    finally:
        flags["claim"] = old


def test_inactive_browser_requires_exclusive_revoked_grants_for_committed_disconnect(monkeypatch):
    first, second = [json.loads(item["body"]) for item in committed_rows()]
    g = object.__new__(NativeGatewaySchemaTransition)
    statements = []
    monkeypatch.setattr(g, "sql", lambda query: statements.append(query) or b"0\n0\n")
    ids = [first["event_id"], second["event_id"]]
    assert not g._closed_history(first, ids)
    assert not g._closed_history(first, ids, committed_disconnect=second)
    db = sqlite3.connect(":memory:")
    db.create_function("UNHEX", 1, lambda value: value)
    db.executescript("""
        CREATE TABLE gateway_launches(lease_id, launch_reference, connection_id, state, expires_at);
        CREATE TABLE gateway_browser_sessions(id, lease_id, launch_reference, session_digest, active, expires_at);
        CREATE TABLE gateway_browser_tickets(id, session_id, launch_reference, ticket_digest, state,
            expires_at, handoff_claim_expires_at, authorization_id);
        CREATE TABLE gateway_claims(authorization_id, lease_id, launch_reference);
        CREATE TABLE gateway_collaboration_transports(id, launch_reference, browser_ticket_digest,
            browser_session_digest, state, source, actor);
    """)
    lease, ref = UUID(first["lease_id"]).hex, first["launch_reference"]
    ticket, browser = first["ticket_digest"], first["browser_session_digest"]
    db.execute("INSERT INTO gateway_launches VALUES(?,?,?,'REVOKED',4)", (lease, ref, first["connection_id"]))
    db.execute("INSERT INTO gateway_browser_sessions VALUES(1,?,?,?,0,20)", (lease, ref, browser))
    db.execute("INSERT INTO gateway_browser_tickets VALUES(1,1,?,?,'REVOKED',5,NULL,1)", (ref, ticket))
    db.execute("INSERT INTO gateway_claims VALUES(1,?,?)", (lease, ref))
    db.execute("INSERT INTO gateway_collaboration_transports VALUES(?,?,?,?,'closed','ordinary','owner')",
               (UUID(first["guacamole_session_id"]).hex, ref, ticket, browser))

    def count(query):
        sql = query.split(";")[0].replace("BINARY ", "").replace("UTC_TIMESTAMP(6)", "10")
        sql = re.sub(r"X'([0-9a-f]+)'", lambda m: "'" + bytes.fromhex(m[1]).decode().replace("'", "''") + "'", sql)
        return db.execute(sql).fetchone()[0]

    assert [count(sql) for sql in statements] == [0, 1]
    for mutation in (
        "UPDATE gateway_browser_sessions SET active=1",
        "UPDATE gateway_launches SET state='ISSUED'",
        "UPDATE gateway_browser_tickets SET state='CONSUMED'",
        "UPDATE gateway_browser_tickets SET expires_at=20",
        "UPDATE gateway_browser_tickets SET handoff_claim_expires_at=20",
        "INSERT INTO gateway_browser_sessions SELECT 2,lease_id,launch_reference,'other',1,20 FROM gateway_browser_sessions",
        "INSERT INTO gateway_browser_tickets SELECT 2,1,launch_reference,'other','READY',20,NULL,1 FROM gateway_browser_tickets",
        "INSERT INTO gateway_claims SELECT 2,lease_id,launch_reference FROM gateway_claims",
    ):
        db.execute("SAVEPOINT prior")
        db.execute(mutation)
        assert count(statements[1]) == 0, mutation
        db.execute("ROLLBACK TO prior")
        db.execute("RELEASE prior")
    db.close()


def test_committed_session_sql_rejects_binding_and_authorization_conflicts():
    # Exercise the actual joins and predicates using in-memory synthetic tables.
    # Translate MySQL binary literals to text under SQLite's default binary collation.
    db = sqlite3.connect(":memory:")
    db.create_function("CHAR_LENGTH", 1, len)
    db.create_function("UNHEX", 1, lambda value: value)
    first, second = committed_rows()
    auth, attempt = UUID(int=80).hex, UUID(int=81).hex
    query = NativeGatewaySchemaTransition._committed_session_query(
        json.loads(first["body"]), json.loads(second["body"]), auth, attempt
    )
    query = re.sub(r"X'([0-9a-f]+)'", lambda match: "'" + bytes.fromhex(
        match[1]).decode().replace("'", "''") + "'", query.replace("BINARY ", ""))
    query = query.replace("UTC_TIMESTAMP(6)", "10")
    common = dict(lease_id=first["lease_id"], launch_reference=first["launch_reference"])
    browser = dict(common, browser_session_digest=first["browser_digest"])
    binding = dict(browser, guacamole_session_id=first["session_id"],
                   connection_id="fixture-connection", ticket_digest=first["ticket_digest"])
    generation = dict(release_generation=3, release_binding_fingerprint="f" * 64)

    def insert(table, **row):
        columns = ",".join(row)
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
        db.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in row)})", tuple(row.values()))

    insert("workspace_leases", **generation, id=first["lease_id"], released_at=6)
    insert("remote_sessions", **generation, **binding, id=11, connected_at=2, disconnected_at=5,
           connect_event_id=first["event_id"], disconnect_event_id=second["event_id"],
           disconnect_reason="fixture-closed")
    insert("guacamole_launch_intents", **common, connection_id="fixture-connection",
           status="EXPIRED", expires_at=4)
    insert("guacamole_launch_claims", **browser, id=auth, redeem_attempt_id=attempt,
           operation="INITIAL_REDEEM", state="CANCELLED", claim_expires_at=4)
    insert("guacamole_revoke_outbox", **common, release_generation=3, delivered_at=6,
           status="SUCCEEDED", required_for_release=1, lease_owner=None, lease_expires_at=None)
    for item in (first, second):
        kind = item["event_type"].upper()
        insert("guacamole_event_receipts", **binding, event_id=item["event_id"], remote_session_id=11,
               event_type=kind, payload_sha256=item["body_sha256"], canonicalization_version="v1",
               status="COMMITTED", result_http_status=200, committed_at=5,
               result_code=f"GUACAMOLE_{kind}_RECORDED", accepted_release_generation=3, witness_recorded_at=5)
    assert db.execute(query).fetchone() == (1,)
    for mutation in (
        "DELETE FROM guacamole_launch_claims",
        "UPDATE guacamole_launch_claims SET id='other'",
        "UPDATE guacamole_launch_claims SET redeem_attempt_id='other'",
        "UPDATE guacamole_launch_claims SET browser_session_digest='other'",
        "UPDATE guacamole_launch_claims SET operation='RECONNECT'",
        "UPDATE guacamole_launch_intents SET connection_id='other'",
        "UPDATE guacamole_event_receipts SET witness_recorded_at=4",
        "UPDATE guacamole_event_receipts SET payload_sha256='other'",
        "UPDATE guacamole_event_receipts SET accepted_release_generation=4",
        "UPDATE remote_sessions SET release_binding_fingerprint=NULL",
        "UPDATE remote_sessions SET release_binding_fingerprint='other'",
        "UPDATE guacamole_revoke_outbox SET required_for_release=0",
    ):
        db.execute("SAVEPOINT fixture")
        db.execute(mutation)
        assert db.execute(query).fetchone() == (0,), mutation
        db.execute("ROLLBACK TO fixture")
        db.execute("RELEASE fixture")
    db.close()


@pytest.mark.parametrize(
    "update",
    [
        {"attempts": 2},
        {"error_code": "COMMIT_RESULT_UNKNOWN"},
        {"error_class": "TIMEOUT"},
        {"status": "IN_FLIGHT"},
        {"status": "READY"},
        {"http_status": 500},
        {"no_delivery_or_worker": 0},
        {"predecessor": "other"},
        {"event_key": "bad"},
        {"ticket_digest": None},
        {"browser_digest": ""},
        {"body_sha256": "0" * 64},
        {"session_id": str(UUID(int=5))},
        {"event_type": "unknown"},
    ],
)
def test_transfer_rejection_cannot_be_inferred_from_unsettled_status(update):
    from runtime_release.schema_native import _historical_groups

    assert _historical_groups(encoded([rejected_start() | update]), 1) is None


@pytest.mark.parametrize(
    "update",
    [
        {"status": "COMPLETED"},
        {"byte_count": 1},
        {"direction": "OTHER"},
        {"transfer_id": "another"},
        {"reason_code": "UNKNOWN"},
        {"collaboration": {}},
        {"lease_id": str(UUID(int=20))},
        {"launch_reference": "other"},
    ],
)
def test_rehashed_mismatched_transfer_is_blocked(update):
    from runtime_release.schema_native import _historical_groups

    item = rejected_start()
    text = json.dumps(
        json.loads(item["body"]) | update, sort_keys=True, separators=(",", ":")
    )
    item.update(body=text, body_sha256=sha256(text.encode()))
    assert _historical_groups(encoded([item]), 1) is None


def test_retained_guard_requires_every_cross_database_and_physical_check(monkeypatch):
    from runtime_release.schema_native import FE010_GATEWAY_HEAD, BACKEND_0038

    g = object.__new__(NativeGatewaySchemaTransition)
    sample = encoded(rows() + [rejected_start()])
    first = b"3\n" + b"0\n" * 7
    flags = {
        "counts": first,
        "recheck": first,
        "physical": True,
        "raw": sample,
        "app": [1, 1] + [0] * 9 + [1],
        "auth": [1, 0],
    }

    def sql(query):
        assert all(q.startswith("SELECT ") for q in query.split(";") if q)
        if "information_schema.innodb_trx" in query:
            return flags.pop("pre", flags["recheck"])
        assert "gateway_collaboration_transports" in query and "REVOKED" in query
        return encode(flags["auth"])

    def encode(parts):
        return ("\n".join(map(str, parts)) + "\n").encode()

    def app_sql(query):
        if query.startswith("SELECT version_num"):
            return BACKEND_0038.encode()
        assert "file_transfer_records" in query and "workspace_lease_slots" in query
        return encode(flags["app"])

    g.parent = SimpleNamespace(retained_rollback=True, sql=app_sql)
    monkeypatch.setattr(g, "schema", lambda: {"head": FE010_GATEWAY_HEAD})
    monkeypatch.setattr(g, "sql", sql)
    monkeypatch.setattr(g, "_dormant_authorizations_closed", lambda *args: True)

    def retired(latest):
        assert latest == datetime(2026, 1, 1, 0, 0, 1, 1, tzinfo=timezone.utc)
        return flags["physical"]

    monkeypatch.setattr(g, "_dormant_tunnel_retired", retired)

    def verify():
        chunks = iter([sample, flags["raw"]])
        flags["pre"] = flags["counts"]
        monkeypatch.setattr(g, "_dormant_outbox_rows", lambda: next(chunks))
        g.assert_no_activity()

    verify()
    for k, value in [
        ("physical", False),
        ("raw", encoded(rows())),
        ("auth", [0, 0]),
        ("auth", [1, 1]),
        ("counts", b"3\n1\n" + b"0\n" * 6),
        ("recheck", b"3\n" + b"0\n" * 6 + b"1\n"),
    ]:
        old = flags[k]
        flags[k] = value
        with pytest.raises(
            ReleaseError, match="SCHEMA_GATEWAY_WRITER_ACTIVITY_PRESENT"
        ):
            verify()
        flags[k] = old
    for i in range(len(flags["app"])):
        flags["app"][i] ^= 1
        with pytest.raises(ReleaseError):
            verify()
        flags["app"][i] ^= 1
    g.parent.retained_rollback = False
    from runtime_release.schema_native import BACKEND_0039

    g.parent.source_head = BACKEND_0038
    g.parent.target_head = BACKEND_0039
    g.parent.spec = {"mode": "app_upgrade"}
    g.parent.retains_gateway_schema = True
    verify()
    g.parent.retains_gateway_schema = False
    with pytest.raises(ReleaseError):
        verify()

def test_recent_denied_connection_requires_closed_transport_and_no_receipts(monkeypatch):
    from runtime_release.schema_native import BACKEND_0038

    sample = rows()
    tunnel = str(UUID(int=9))
    for item in sample:
        item["session_id"] = tunnel
        item["event_key"] = item["event_key"].replace("fixture-tunnel", tunnel)
        item["body"] = item["body"].replace("fixture-tunnel", tunnel)
        item["body_sha256"] = sha256(item["body"].encode())
    sample[1]["predecessor"] = sample[0]["event_key"]
    g = object.__new__(NativeGatewaySchemaTransition)
    state = {"proof": [1, 1] + [0] * 10, "closed": 1}

    def app_sql(query):
        if query.startswith("SELECT version_num"):
            return BACKEND_0038.encode()
        assert "BINARY status='EXPIRED'" in query and "released_at IS NOT NULL" in query
        assert "guacamole_event_receipts" in query
        return "\n".join(map(str, state["proof"])).encode()

    def gateway_sql(query):
        assert "BINARY g.state='closed'" in query and "BINARY l.connection_id=" in query
        return str(state["closed"]).encode() + b"\n0\n"

    g.parent = SimpleNamespace(retained_rollback=True, sql=app_sql)
    monkeypatch.setattr(g, "sql", gateway_sql)
    monkeypatch.setattr(g, "_dormant_outbox_rows", lambda: encoded(sample))
    monkeypatch.setattr(g, "_dormant_authorizations_closed", lambda *args: False)
    monkeypatch.setattr(g, "_dormant_tunnel_retired", lambda restart: restart is None)
    assert g._prove_retained_history(2)
    state["closed"] = 0
    assert not g._prove_retained_history(2)
    state["closed"] = 1
    for i in range(len(state["proof"])):
        state["proof"][i] ^= 1
        assert not g._prove_retained_history(2)
        state["proof"][i] ^= 1
    g.parent.retained_rollback = False
    assert not g._prove_retained_history(2)
