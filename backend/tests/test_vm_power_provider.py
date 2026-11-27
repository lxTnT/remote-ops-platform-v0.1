import io
import json
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from app.proxmox.power import PowerConfig, PowerError, PowerProvider, Target


@pytest.fixture
def transport(tmp_path, monkeypatch):
    target = Target(
        instance_id=uuid4(),
        node="qa-node",
        vm_id=200,
        vm_uuid=uuid4(),
        connection_id="private-fixture",
        rdp_host="192.0.2.8",
    )
    token = tmp_path / "token"
    token.write_text("synthetic@pve!power=test-secret")
    config = PowerConfig(
        base_url="https://server.invalid:8006/api2/json",
        token_file=token,
        ca_file=tmp_path / "ca",
        targets=[target],
    )
    monkeypatch.setattr("app.proxmox.power.ssl.create_default_context", lambda **_: None)
    reqs = []
    upid = "UPID:qa-node:00000001:00000002:00000003:qmshutdown:200:synthetic@pve!power:"
    replies = {
        "qemu/200/config": {"smbios1": "uuid=" + str(target.vm_uuid)},
        "qemu/200/status/current": {"vmid": 200, "status": "running", "maxmem": 1024**3},
        "status": {"memory": {"free": 2 * 1024**3}},
        "qemu/200/status/shutdown": upid,
    }

    def open_(request, timeout):
        assert timeout <= 5
        assert request.headers["Authorization"] == "PVEAPIToken=synthetic@pve!power=test-secret"
        path = urlsplit(request.full_url).path.split("/qa-node/")[1]
        reqs.append((path, request.method, request.data))
        return io.BytesIO(json.dumps({"data": replies[path]}).encode())

    monkeypatch.setattr("app.proxmox.power.build_opener", lambda *_: SimpleNamespace(open=open_))
    return PowerProvider(config), target, reqs, replies


def test_fixed_actions_and_memory_budget(transport):
    p, t, requests, replies = transport
    observed = p.state(t)
    assert p.can_start(t, observed)
    replies["status"]["memory"]["free"] -= 1
    assert not p.can_start(t, observed)
    assert p.submit(t, "SHUTDOWN") == replies["qemu/200/status/shutdown"]
    assert requests[-1] == ("qemu/200/status/shutdown", "POST", b"forceStop=0&timeout=120")
    with pytest.raises(PowerError):
        p.submit(t, "STOP")
    with pytest.raises(PowerError):
        p.submit(t.model_copy(update={"vm_id": 201}), "START")
    assert sum(r[1] == "POST" for r in requests) == 1


def test_pve_control_proves_stable_identity_and_scope(transport):
    p, t, _, replies = transport
    replies["qemu/200/config"]["smbios1"] = "uuid=" + str(uuid4())
    with pytest.raises(PowerError, match="POWER_TARGET_MISMATCH"):
        p.state(t)
    replies["qemu/200/config"]["smbios1"] = "uuid=" + str(t.vm_uuid)
    replies["qemu/200/status/current"]["ha"] = {"managed": 1}
    with pytest.raises(PowerError, match="POWER_VM_HA_MANAGED"):
        p.state(t)
    with pytest.raises(PowerError):
        p.task_state(t, "START", replies["qemu/200/status/shutdown"])


@pytest.mark.parametrize(
    ("packet", "accepted"),
    [
        ("030000130ed000000000000200080002000000", True),
        ("030000130ed000000000000300080002000000", False),
        ("485454502f312e31", False),
        ("", False),
    ],
)
def test_rdp_requires_negotiation_not_just_tcp(transport, monkeypatch, packet, accepted):
    provider, target, *_ = transport

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def sendall(self, data):
            assert data == bytes.fromhex("030000130ee00000000000010008000b000000")

        def makefile(self, mode):
            return io.BytesIO(bytes.fromhex(packet))

    monkeypatch.setattr(
        "app.proxmox.power.socket.create_connection", lambda *_args, **_kw: Socket()
    )
    assert provider.rdp_ready(target) is accepted
