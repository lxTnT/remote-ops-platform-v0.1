"""Isolated API/host contract, no DNS or live certificates."""

import json
import socket
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.api import https_settings as api
from app.core.config import get_settings
from app.db.models import AuditLog
from app.integration_observation import BrowserCertificateObservation

URL = "/api/v1/admin/settings/https"
REV = "a" * 64
HOST = "192.0.2.42"
SECRET = "synthetic-secret-not-public"
CHECK = {"revision": REV}


def _entry(host=HOST):
    return {
        "host": host,
        "version": "a" * 32,
        "issuer": "Synthetic Issuer",
        "subject": "test.invalid",
        "domains": ["*.test.invalid", HOST],
        "dns": "IP",
        "observed_at": "2026-12-01T10:00:00Z",
        "expires_at": "2027-01-01T10:00:00Z",
        "created_at": None,
        "checks": [],
        "fingerprint": "b" * 64,
    }


def _view():
    return {
        "revision": REV,
        "current": _entry(),
        "authority": {
            "subject": "RemoteOps Internal CA",
            "issuer": "RemoteOps Internal CA",
            "observed_at": "2026-12-01T10:00:00Z",
            "expires_at": "2036-12-01T10:00:00Z",
            "fingerprint": "c" * 64,
            "checks": [],
            "certificate_pem": "-----BEGIN CERTIFICATE-----\npublic\n-----END CERTIFICATE-----\n",
        },
        "draft": None,
        "history": [],
        "presets": ["ops-test"],
        "can_apply": False,
        "block_reason": "NO_DRAFT",
        "operation": None,
    }


@pytest.fixture
def managed(admin_context, monkeypatch):
    factory, admin, operator = admin_context
    config = get_settings().model_copy(
        update={
            "resource_onboarding_enabled": True,
            "resource_onboarding_socket_path": "/run/remote-ops-onboarding/control.sock",
            "browser_transport_mode": "https",
        }
    )
    peer = SimpleNamespace(sent=[], view=_view(), response=None, frame=None, fail=False)

    # Use a fake module on the API transport only, not the ASGI loop's sockets.
    class Channel:
        def __init__(self, family, kind):
            assert (family, kind) == (100, socket.SOCK_STREAM)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def settimeout(self, timeout):
            assert 0 < timeout <= 15

        def connect(self, path):
            assert path == "/run/remote-ops-onboarding/https.sock"

        def sendall(self, raw):
            assert int.from_bytes(raw[:4], "big") == len(raw) - 4
            obj = json.loads(raw[4:])
            assert set(obj) == {"action", "actor_id", "payload"}
            assert obj["actor_id"] == str(admin.id)
            if obj["action"] != "get":
                with factory() as db:
                    assert db.scalar(
                        select(AuditLog.id).where(
                            AuditLog.action == "HTTPS_" + obj["action"].upper(),
                            AuditLog.result == "PENDING",
                        )
                    )
            peer.sent.append(obj)
            response = json.dumps(peer.response or {"ok": True, "view": peer.view}).encode()
            self.frame = (
                peer.frame
                if peer.frame is not None
                else len(response).to_bytes(4, "big") + response
            )

        def recv(self, length):
            if peer.fail:
                raise TimeoutError(SECRET)
            n = min(length, 3)
            chunk, self.frame = self.frame[:n], self.frame[n:]
            return chunk

    monkeypatch.setattr(
        api,
        "socket",
        SimpleNamespace(
            AF_UNIX=100,
            SOCK_STREAM=socket.SOCK_STREAM,
            socket=Channel,
        ),
    )
    with _client(factory, admin=admin) as client:
        client.app.dependency_overrides[get_settings] = lambda: config
        yield client, peer, config


def _logs(factory):
    with factory() as db:
        return db.scalars(
            select(AuditLog)
            .where(AuditLog.object_type == "HTTPS_SETTINGS")
            .order_by(AuditLog.occurred_at)
        ).all()


def test_read_preserves_ip_check_updates_only_verified_observation(admin_context, managed):
    factory, _, _ = admin_context
    client, peer, _ = managed
    response = client.get(URL)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == peer.view and not _logs(factory)
    with factory() as db:
        assert db.get(BrowserCertificateObservation, 1) is None
    peer.view["draft"] = dict(
        _entry("next.test.invalid"),
        dns="UNKNOWN",
        checks=["DNS_PENDING"],
        expires_at="2030-01-01T00:00:00Z",
    )
    peer.view["block_reason"] = "DOMAIN_PENDING"
    resp = client.post(URL + "/check", json=CHECK)
    assert resp.status_code == 200 and resp.json()["current"]["host"] == HOST
    assert resp.json()["draft"]["checks"] == ["DNS_PENDING"]
    data = client.get("/api/v1/admin/settings/integrations").json()["browser"]
    assert data["certificate_expires_at"] == peer.view["current"]["expires_at"]
    peer.view["current"].update(checks=["CHAIN_INVALID"], observed_at="2026-12-02T10:00:00Z")
    assert client.post(URL + "/check", json=CHECK).status_code == 200
    with factory() as db:
        assert db.get(BrowserCertificateObservation, 1).observed_at == datetime(2026, 12, 1, 10)


def test_only_admin_and_same_origin_can_change(admin_context, managed):
    factory, _, operator = admin_context
    client, peer, _ = managed
    for user, expected in [(None, 401), (operator, 403)]:
        with _client(factory, admin=None, operator=user) as other:
            assert other.get(URL).status_code == expected
            assert other.post(URL + "/check", json=CHECK).status_code == expected
    assert (
        client.post(
            URL + "/check", json=CHECK, headers={"Origin": "https://wrong.invalid"}
        ).status_code
        == 403
    )
    assert not peer.sent and not _logs(factory)


def test_draft_modes_history_and_acceptance_audit(admin_context, managed, caplog):
    factory, admin, _ = admin_context
    client, peer, _ = managed
    payloads = [
        ("draft", dict(CHECK, host=HOST, key_mode="CURRENT")),
        (
            "draft",
            dict(
                CHECK,
                host=HOST,
                key_mode="UPLOAD",
                certificate_pem="public-fixture",
                private_key_pem=SECRET,
            ),
        ),
        ("draft", dict(CHECK, host=HOST, key_mode="PRESET", preset="ops-test")),
        ("restore", dict(CHECK, version="c" * 32)),
        ("discard", CHECK),
        ("apply", dict(CHECK, confirm_host=HOST)),
    ]
    for action, payload in payloads:
        if action == "apply":
            peer.view.update(operation="d" * 32, block_reason="BUSY", draft=_entry())
        result = client.post(URL + "/" + action, json=payload)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert SECRET not in result.text
        assert peer.sent[-1] == {"actor_id": str(admin.id), "action": action, "payload": payload}
    logs = _logs(factory)
    assert len(logs) == 2 * len(payloads)
    assert logs[-1].result == "RECORDED" and logs[-1].change_summary["operation_id"] == "d" * 32
    for i in range(0, len(logs), 2):
        assert logs[i].object_id == logs[i + 1].object_id
        assert logs[i].result == "PENDING"
        assert logs[i].actor_user_id == admin.id
    assert SECRET not in caplog.text + str([log.change_summary for log in logs])
    audit = client.get("/api/v1/admin/audit-logs?category=OPERATION&object_type=HTTPS_SETTINGS")
    assert audit.json()["total"] == len(logs)
    assert SECRET not in audit.text and "public-fixture" not in audit.text


def test_reject_invalid_inputs_without_echo_or_rpc(managed, caplog):
    client, peer, _ = managed
    draft = dict(CHECK, host=HOST, key_mode="CURRENT")
    for data in [
        {**draft, SECRET: True},
        dict(draft, private_key_pem=SECRET),
        dict(draft, actor_id=SECRET),
        dict(draft, key_mode="UPLOAD"),
        dict(draft, key_mode="PRESET", preset="../" + SECRET),
        dict(draft, revision="x" * 64),
        dict(draft, host="127.0.1"),
        dict(draft, host="name.invalid:443"),
        dict(draft, host="https://unsafe.invalid"),
        dict(draft, host="untrusted\nserver"),
        dict(draft, certificate_pem=SECRET + "c" * 131072),
        dict(draft, key_mode="UPLOAD", private_key_pem=SECRET + "k" * 32768),
    ]:
        resp = client.post(URL + "/draft", json=data)
        assert resp.status_code == 422 and SECRET not in resp.text
        assert resp.json()["error"]["code"] == "HTTPS_INVALID_INPUT"
    for raw, expected in [
        (b"{", 422),
        (b'{"revision":"' + REV.encode() + b'","revision":"' + REV.encode() + b'"}', 422),
        ((b"a" * 1024 for _ in range(257)), 413),
    ]:
        resp = client.post(
            URL + "/check", content=raw, headers={"Content-Type": "application/json"}
        )
        assert resp.status_code == expected and resp.headers["cache-control"] == "no-store"
    assert not peer.sent and SECRET not in caplog.text


def test_reject_unexpected_response_fields_and_invalid_envelopes(managed):
    client, peer, _ = managed
    for reply in [
        {"ok": True, "view": dict(_view(), history=[dict(_entry(), private_key_pem=SECRET)])},
        {"ok": True, "view": dict(_view(), presets=["/etc/" + SECRET])},
        {
            "ok": True,
            "view": dict(_view(), current=dict(_entry(), subject="-----BEGIN PRIVATE KEY-----")),
        },
        {"ok": True, "view": dict(_view(), current=dict(_entry(), checks=[SECRET]))},
        {"ok": True, "view": dict(_view(), can_apply=True)},
        {"ok": False, "code": SECRET},
        {"ok": False, "code": "HTTPS_CONFLICT", "details": SECRET},
    ]:
        peer.response = reply
        resp = client.get(URL)
        assert resp.status_code == 503 and SECRET not in resp.text
    for malformed in (b"", b"x", b"\x00\x04\x00\x01", b"\x00\x00\x00\x06{}"):
        peer.frame = malformed
        assert client.get(URL).status_code == 503


def test_timeout_is_unknown_no_replay_and_legacy_settings_available(admin_context, managed, caplog):
    factory, _, _ = admin_context
    client, peer, config = managed
    peer.fail = True
    response = client.post(URL + "/apply", json=dict(CHECK, confirm_host=HOST))
    assert response.status_code == 503 and SECRET not in response.text + caplog.text
    assert [row.result for row in _logs(factory)] == ["PENDING", "UNKNOWN"]
    assert len(peer.sent) == 1
    config.resource_onboarding_enabled = False
    assert client.get(URL).status_code == 503
    assert client.get("/api/v1/admin/settings/integrations").status_code == 200
    assert len(peer.sent) == 1


def test_conflict_and_host_rejection_have_fixed_error_codes(admin_context, managed):
    factory, _, _ = admin_context
    client, peer, _ = managed
    for code, status in [
        ("HTTPS_CONFLICT", 409),
        ("HTTPS_APPLY_BLOCKED", 409),
        ("HTTPS_APPLY_FAILED", 502),
        ("HTTPS_INVALID_INPUT", 422),
    ]:
        peer.response = {"ok": False, "code": code}
        resp = client.post(URL + "/apply", json=dict(CHECK, confirm_host=HOST))
        assert resp.status_code == status and resp.json()["error"]["code"] == code
        assert _logs(factory)[-1].result == "FAILURE"


def test_apply_cannot_claim_success_without_matching_accepted_receipt(admin_context, managed):
    factory, _, _ = admin_context
    client, peer, _ = managed
    for update in [
        {},
        dict(block_reason="BUSY", draft=_entry()),
        dict(block_reason="BUSY", draft=_entry("other.invalid"), operation="b" * 32),
    ]:
        peer.view = dict(_view(), **update)
        result = client.post(URL + "/apply", json=dict(CHECK, confirm_host=HOST))
        assert result.status_code == 503
        assert _logs(factory)[-1].result == "UNKNOWN"
    assert len(peer.sent) == 3
