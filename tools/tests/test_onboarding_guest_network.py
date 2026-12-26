"""Exercise the real host dispatcher with local encrypted records. Never open a socket."""

import json
from uuid import UUID, uuid4

import pytest
from test_onboarding_connection_edit import fixture

from app.workspaces.onboarding_rpc import OnboardingRpcError, _validate_response
from runtime_release import onboarding
from runtime_release.asset_store import AssetStore, record_bytes
from runtime_release.core import ReleaseError, sha256


def setup_host(tmp_path):
    case = fixture(tmp_path)
    store = AssetStore("test", parent=tmp_path.resolve())
    store.initialize()
    case.adapter.asset_store = store
    raw = case.raw.replace(b"rdp.example.invalid", b"192.168.81.10")
    base = record_bytes(raw, "imported")
    extra = base.replace(b"connection.imported.", b"connection.peer.")
    raw = base + b"\n" + extra.replace(b"192.168.81.10", b"192.168.81.11")
    case.catalog.write_bytes(raw)
    case.state.loaded = sha256(raw)
    src = json.loads(case.values["APP_REGISTRATION_SOURCE_JSON"])
    src["declarations"].append({**case.target, "connection_id": "peer", "proxmox_vm_id": 76})
    case.values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(src)
    op = str(uuid4())
    store.stage("imported", op, base.replace(b"3389", b"3392"))
    store.publish("imported", None, op)
    case.request.update(action="network", observed_ipv4="192.168.81.32", verified_peers=[])
    return case


def test_dispatch_uses_current_private_overlay_and_resolves_catalog_collision(
    tmp_path, monkeypatch
):
    case = setup_host(tmp_path)
    seen = []
    monkeypatch.setattr(
        onboarding, "_rdp_negotiation", lambda ip, port: not seen.append((ip, port))
    )
    response = case.host._dispatch(case.request)
    assert _validate_response("network", UUID(case.instance), response)["result"] == "READY"
    assert seen == [("192.168.81.32", 3392)]
    duplicate = case.request | {"observed_ipv4": "192.168.81.11"}
    result = case.host._dispatch(duplicate)
    assert result["result"] == "ADDRESS_CONFLICT" and result["peers"] == ["peer"]
    assert len(seen) == 1
    assert case.host._dispatch(duplicate | {"verified_peers": ["peer"]})["result"] == "READY"
    assert seen[-1] == ("192.168.81.11", 3392)
    with pytest.raises(OnboardingRpcError):
        _validate_response("network", UUID(case.instance), response | {"peers": ["peer"]})
    with pytest.raises(ReleaseError):
        case.host._dispatch(case.request | {"port": 4444})


def test_dispatch_refuses_out_of_scope_before_probe(tmp_path, monkeypatch):
    case = setup_host(tmp_path)
    monkeypatch.setattr(onboarding, "_rdp_negotiation", lambda *_: pytest.fail("unexpected probe"))
    for invalid in ("192.168.80.7", "192.168.81.0", "192.168.81.255", "not-an-ip", "127.0.0.1"):
        assert (
            case.host._dispatch(case.request | {"observed_ipv4": invalid})["result"]
            == "ADDRESS_INVALID"
        )
    monkeypatch.setattr(onboarding, "_rdp_negotiation", lambda *_: False)
    assert case.host._dispatch(case.request)["result"] == "RDP_NOT_READY"


@pytest.mark.parametrize(
    "protocol,ok", [(2, True), (8, True), (1, False), (0, False), (None, False)]
)
def test_nla_only_fragmented_reply_and_timeout(monkeypatch, protocol, ok):
    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def sendall(self, packet):
            assert packet == bytes.fromhex("030000130ee00000000000010008000b000000")

        def settimeout(self, seconds):
            assert 0 < seconds <= 1.5

        def recv(self, count):
            if protocol is None:
                raise TimeoutError
            packet = bytes.fromhex("030000130ed0000000000002000800") + protocol.to_bytes(
                4, "little"
            )
            return packet[-count:][:4]

    monkeypatch.setattr(onboarding.socket, "create_connection", lambda *args, **kwargs: Socket())
    assert onboarding._rdp_negotiation("192.168.81.11", 3392) is ok
