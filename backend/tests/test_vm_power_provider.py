import io
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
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
        url = urlsplit(request.full_url)
        if url.path.endswith("/access/permissions"):
            path = "permissions:" + parse_qs(url.query)["path"][0]
        else:
            path = url.path.split("/qa-node/")[1]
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


def test_worker_verifies_exact_target_capabilities_before_arming(transport):
    p, t, requests, replies = transport
    vm_path, node_path = "/vms/200", "/nodes/qa-node"
    replies["permissions:" + vm_path] = {vm_path: {"VM.Audit": 0, "VM.PowerMgmt": 0}}
    replies["permissions:" + node_path] = {node_path: {"Sys.Audit": 0}}
    p.check_capability(t)
    del replies["permissions:" + vm_path][vm_path]["VM.PowerMgmt"]
    with pytest.raises(PowerError, match="POWER_TARGET_NOT_AUTHORIZED"):
        p.check_capability(t)
    assert all(method == "GET" for _, method, _ in requests)


def test_task_window_needs_original_shutdown_and_full_auditor_visibility(transport, monkeypatch):
    provider, target, _, _ = transport
    upid = "UPID:qa-node:00000001:00000002:00000003:qmshutdown:200:synthetic@pve!power:"
    anchor = {
        "upid": upid,
        "node": target.node,
        "type": "qmshutdown",
        "id": "200",
        "status": "OK",
        "starttime": 3,
        "endtime": 6,
    }
    foreign = {
        **anchor,
        "upid": upid.replace(
            "qmshutdown:200:synthetic@pve!power", "qmstart:200:console@pve"
        ).replace("00000003:", "00000008:"),
        "starttime": 8,
        "endtime": 9,
        "type": "qmstart",
    }
    history = [anchor]
    active = []
    permission = True
    count_override = None

    def read(t, path, body=None, *, envelope=False):
        assert t is target and body is None
        if path == "status":
            if not permission:
                raise PowerError("POWER_FORBIDDEN")
            return {"memory": {"free": 100}}
        assert envelope and path.startswith("tasks?")
        q = parse_qs(path.split("?", 1)[1])
        rows = active if q["source"] == ["active"] else history
        if "since" in q:
            assert q["since"] == ["3"]
        if "vmid" in q:
            assert q["vmid"] == ["200"]
        return {
            "data": rows,
            **(
                {"total": count_override if count_override is not None else len(rows)}
                if rows
                else {}
            ),
        }

    monkeypatch.setattr(provider, "_call", read)
    provider.verify_task_history(target, upid)
    shell = {
        **foreign,
        "type": "vncshell",
        "id": "",
        "status": "RUNNING",
        "upid": foreign["upid"].replace("qmstart:200:", "vncshell::"),
    }
    active.append(shell)
    provider.verify_task_history(target, upid)
    active[0] = {**shell, "id": "200", "upid": shell["upid"].replace("vncshell::", "vncshell:200:")}
    with pytest.raises(PowerError, match="EXTERNAL_TASK"):
        provider.verify_task_history(target, upid)
    active[0] = {
        **shell,
        "type": "stopall",
        "upid": shell["upid"].replace("vncshell::", "stopall::"),
    }
    with pytest.raises(PowerError, match="EXTERNAL_TASK"):
        provider.verify_task_history(target, None)
    active.clear()
    history.append(foreign)
    with pytest.raises(PowerError, match="PROVENANCE"):
        provider.verify_task_history(target, upid)
    history.clear()
    with pytest.raises(PowerError, match="PROVENANCE"):
        provider.verify_task_history(target, upid)
    history.append(anchor)
    count_override = 40
    with pytest.raises(PowerError, match="HISTORY"):
        provider.verify_task_history(target, upid)
    count_override = 600
    with pytest.raises(PowerError, match="HISTORY"):
        provider.verify_task_history(target, upid)
    count_override = None
    active.append({**foreign, "status": "RUNNING"})
    with pytest.raises(PowerError, match="EXTERNAL_TASK"):
        provider.verify_task_history(target, None)
    active.clear()
    permission = False
    with pytest.raises(PowerError, match="FORBIDDEN"):
        provider.verify_task_history(target, None)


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


def test_ready_uses_current_endpoint_and_never_falls_back_for_missing_binding(
    transport, monkeypatch
):
    provider, target, *_ = transport
    observed = []

    def connect(endpoint, timeout):
        observed.append(endpoint)
        raise OSError("simulated")

    monkeypatch.setattr("app.proxmox.power.socket.create_connection", connect)
    provider.config = provider.config.model_copy(update={
        "rdp_endpoints": {target.instance_id: ("changed.example.test", 3395)}
    })
    assert not provider.rdp_ready(target)
    provider.config = provider.config.model_copy(update={"rdp_endpoints": {}})
    assert not provider.rdp_ready(target)
    assert observed == [("changed.example.test", 3395)]
