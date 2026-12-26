import json
import sys
import uuid
from contextlib import nullcontext
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from test_https_store import lab, store  # noqa: F401
from runtime_release import https_service as host, locks
from runtime_release.core import ReleaseError


IP = "192.0.2.10"
ACTOR = str(uuid.uuid4())


def request(ctrl, action="get", view=None, **payload):
    if view:
        payload["revision"] = view["revision"]
    return ctrl.dispatch(dict(action=action, actor_id=ACTOR, payload=payload))


@pytest.fixture
def ctrl(store, lab, tmp_path, monkeypatch):  # noqa: F811
    conf = tmp_path / "server.conf"
    conf.write_bytes(f"""server {{
    server_name {IP};
    ssl_certificate {lab.cert.as_posix()};
    ssl_certificate_key {lab.key.as_posix()};
}}
server {{
    server_name {IP};
    return 308 https://{IP}$request_uri;
}}
""".encode())
    nginx = host.Nginx(conf, lab.root, runner=lambda action: None)
    fingerprint = store.inspect(IP, lab.cert, lab.key)["fingerprint"]
    monkeypatch.setattr(nginx, "probe", lambda *a, **k: fingerprint)
    monkeypatch.setattr(locks, "HighMutex", lambda _: nullcontext())
    return host.Controller(store, nginx, IP, lambda _: "revision-1", lambda *_: False)


def test_no_publish_before_host_validation(ctrl, lab, monkeypatch):  # noqa: F811
    state = request(ctrl)
    old = ctrl.nginx.config.read_bytes()
    monkeypatch.setattr(host, "lookup", lambda name, _: "IP" if name == IP else "UNKNOWN")
    view = request(ctrl, "draft", state, host=lab.host, key_mode="UPLOAD",
                   certificate_pem=lab.cert.read_text(), private_key_pem=lab.key.read_text())
    assert view["current"]["host"] == IP and view["block_reason"] == "DOMAIN_PENDING"
    assert all(
        word not in json.dumps(view["current"]) + json.dumps(view["draft"])
        for word in ["PRIVATE", "BEGIN", str(lab.key)]
    )
    with pytest.raises(ReleaseError, match="HTTPS_CONFLICT"):
        request(ctrl, "discard", state)
    monkeypatch.setattr(host, "lookup", lambda name, _: "IP" if name == IP else "MATCH")
    checked = request(ctrl, "check", view)
    assert checked["block_reason"] == "VALIDATION_REQUIRED"
    with pytest.raises(ReleaseError, match="HTTPS_APPLY_BLOCKED"):
        request(ctrl, "apply", checked, confirm_host=lab.host)
    ctrl.binding = lambda _: "revision-2"
    assert request(ctrl)["block_reason"] == "CHECK_FAILED"
    result = request(ctrl, "discard", request(ctrl))
    assert result["revision"] != state["revision"] and result["draft"] is None
    assert not list(ctrl.store.versions.iterdir()) and ctrl.nginx.config.read_bytes() == old


def test_publish_then_restore_to_draft_only(ctrl):
    view = request(ctrl, "draft", request(ctrl), host=IP, key_mode="CURRENT")
    ctrl.permitted = lambda version, domain: version == view["revision"] and not domain
    with pytest.raises(ReleaseError, match="HTTPS_APPLY_BLOCKED"):
        request(ctrl, "apply", view, confirm_host="wrong.test")
    operation = request(ctrl, "apply", view, confirm_host=IP)
    assert operation["block_reason"] == "BUSY"
    ctrl.worker.join(15)
    current = request(ctrl)
    assert current["operation"] is None and current["current"]["version"] == view["draft"]["version"]
    saved = ctrl.nginx.config.read_bytes()
    restored = request(ctrl, "restore", current, version=current["history"][0]["version"])
    assert restored["draft"]["version"] != current["history"][0]["version"]
    assert restored["current"]["version"] == current["current"]["version"]
    assert not restored["can_apply"] and ctrl.nginx.config.read_bytes() == saved


def test_no_repeat_after_lost_receipt(ctrl, monkeypatch):
    ctrl.permitted = lambda *_: True
    draft = request(ctrl, "draft", request(ctrl), host=IP, key_mode="CURRENT")
    monkeypatch.setattr(ctrl.nginx, "rotate", lambda *_: pytest.fail("unexpected retry"))
    monkeypatch.setattr(ctrl, "apply", lambda directory: None)
    operation = request(ctrl, "apply", draft, confirm_host=IP)
    ctrl.worker.join(5)
    blocked = request(ctrl)
    assert blocked["block_reason"] == "RECOVERY_REQUIRED"
    with pytest.raises(ReleaseError, match="HTTPS_APPLY_BLOCKED"):
        request(ctrl, "apply", blocked, confirm_host=IP)
    assert not ctrl.reconcile(ctrl.store.root / operation["operation"])
    assert request(ctrl)["operation"] is None


def test_live_drift_and_reject_extra_inputs(ctrl, monkeypatch):
    monkeypatch.setattr(ctrl.nginx, "probe", lambda *_: "a" * 64)
    state = request(ctrl)
    assert state["current"]["checks"] == ["DRIFT"]
    with pytest.raises(ReleaseError, match="HTTPS_UNAVAILABLE"):
        request(ctrl, "windows-package")
    with pytest.raises(ReleaseError, match="HTTPS_INVALID_INPUT"):
        request(ctrl, "draft", state, key_mode="CURRENT", host=IP, path="example")
    with pytest.raises(ReleaseError, match="HTTPS_INVALID_INPUT"):
        request(ctrl, "draft", state, key_mode="CURRENT", host=IP + ":8888")
    with pytest.raises(ReleaseError, match="HTTPS_INVALID_INPUT"):
        request(ctrl, "restore", state, version="a" * 32)


def test_package_requires_live_leaf_under_pinned_root(ctrl, lab, monkeypatch):
    current = request(ctrl)["current"]["fingerprint"]
    pinned = []

    def probe(hostname, *, trusted_pem=None):
        assert hostname == IP
        if trusted_pem:
            pinned.append(trusted_pem)
        return current if len(pinned) < 2 else "0" * 64

    monkeypatch.setattr(ctrl.nginx, "probe", probe)
    assert request(ctrl, "windows-package")["authority"]["certificate_pem"] == lab.root.read_text()
    assert pinned == [lab.root.read_text()]
    with pytest.raises(ReleaseError, match="HTTPS_UNAVAILABLE"):
        request(ctrl, "windows-package")
    with pytest.raises(ReleaseError, match="HTTPS_INVALID_INPUT"):
        request(ctrl, "windows-package", host="other.invalid")
    ctrl.store.ca_digest = "0" * 64
    assert request(ctrl)["authority"]["checks"] == ["UNAVAILABLE"]
    with pytest.raises(ReleaseError, match="HTTPS_UNAVAILABLE"):
        request(ctrl, "windows-package")
    assert not ctrl.pointer.exists()


def test_package_tls_probe_trusts_only_the_downloaded_ca(ctrl, lab, monkeypatch):
    import socket
    import ssl
    from concurrent.futures import ThreadPoolExecutor

    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.num_tickets = 0
    server_context.load_cert_chain(lab.cert, lab.key)
    nginx = host.Nginx(ctrl.nginx.config, lab.root)

    def serve(server):
        try:
            with server_context.wrap_socket(server, server_side=True):
                return True
        except ssl.SSLError:
            return False

    def probe(pem):
        with ThreadPoolExecutor(max_workers=1) as pool:
            client, server = socket.socketpair()
            with client, server:
                server.settimeout(5)
                client.settimeout(5)
                monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: client)
                handshake = pool.submit(serve, server)
                result = nginx.probe(IP, trusted_pem=pem)
                assert handshake.result()
                return result

    expected = ctrl.store.inspect(IP, lab.cert, lab.key)["fingerprint"]
    assert probe(lab.root.read_text()) == expected
    with pytest.raises(ssl.SSLCertVerificationError):
        probe(lab.other)


def test_wire_protocol_rechecks_peer_and_rejects_duplicate_fields(ctrl, monkeypatch):
    import socket
    from unittest.mock import Mock
    from runtime_release import onboarding

    monkeypatch.setattr(onboarding, "read_socket_peer", lambda _: "verified-peer")
    verifier = Mock()

    def exchange(raw):
        client, server = socket.socketpair()
        with client, server:
            client.sendall(len(raw).to_bytes(4, "big") + raw)
            host.handle(server, verifier, ctrl)
            return json.loads(host.exact(client, int.from_bytes(host.exact(client, 4), "big")))

    raw = json.dumps(dict(action="get", actor_id=ACTOR, payload={})).encode()
    response = exchange(raw)
    assert response["ok"] and response["view"]["current"]["host"] == IP
    assert verifier.verify.call_count == 2
    assert exchange(b'{"action":"apply",' + raw[1:]) == dict(ok=False, code="HTTPS_INVALID_INPUT")
    verifier.verify.side_effect = ReleaseError("PEER_FORBIDDEN")
    assert exchange(raw) == dict(ok=False, code="HTTPS_UNAVAILABLE")
