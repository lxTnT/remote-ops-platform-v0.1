"""Synthetic worker/host protocol tests. Never contact Docker, PVE, or a Windows VM."""

import hashlib
import importlib.util
import io
import json
import stat
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest

from app.proxmox import power


@pytest.fixture
def host(monkeypatch):
    repo = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(repo / "tools"))
    spec = importlib.util.spec_from_file_location(
        "dynamic_vm_power_service", repo / "deploy/p2-003/scripts/vm-power-service.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record(connection, hostname, port):
    fields = {
        "protocol": "rdp",
        "parameter.hostname": hostname,
        "parameter.port": port,
        "parameter.security": "nla",
        "parameter.username": "fixture-only",
        "parameter.password": "synthetic",
    }
    return "".join(
        f"connection.{connection}.{name}={value}\n" for name, value in fields.items()
    ).encode()


@pytest.fixture
def scope(tmp_path):
    targets = [
        dict(
            instance_id=uuid4().hex.upper(), vm_uuid=uuid4().hex.upper(), vm_id=number,
            node="fixture", connection_id=f"desktop-{number}", rdp_host=address,
        )
        for number, address in [(901, "2001:0db8::1"), (902, "second.example.test")]
    ]
    raw = dict(
        targets=targets, snapshot_vm_ids=[901], base_url="https://192.0.2.11/api2/json/",
        token_file=str(tmp_path / "token"), ca_file=str(tmp_path / "ca"),
    )
    config = power.PowerConfig.model_validate(raw)
    declarations = [
        dict(provider="primary", proxmox_node=item.node, proxmox_vm_id=item.vm_id,
             connection_id=item.connection_id, certificate_policy="STRICT")
        for item in config.targets
    ]
    projection = dict(version=1, state="ACTIVE", source_version_marker=str(uuid4()),
                      declarations=declarations)
    values = dict(
        APP_REGISTRATION_ENABLED="true", APP_REGISTRATION_SOURCE_JSON=json.dumps(projection)
    )
    api = dict(
        Id="api-current",
        Image="synthetic-image",
        State={"Running": True, "Health": {"Status": "healthy"}},
        Config={"Env": [f"{key}={value}" for key, value in values.items()]},
    )
    return SimpleNamespace(
        raw=raw, config=config, api=api, values=values, projection=projection,
        digests=[config.target_digest(item) for item in config.targets],
    )


def test_endpoint_scope_and_snapshot_scope_have_separate_allowlists(host, scope):
    first, second = scope.digests
    assert host.registered_targets(scope.values, scope.api, scope.raw) == {
        first: scope.raw["targets"][0], second: scope.raw["targets"][1],
    }
    assert host.registered_snapshot_targets(scope.values, scope.api, scope.raw) == {first}
    scope.projection["declarations"][0]["connection_id"] = "different"
    scope.values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(scope.projection)
    assert host.registered_targets(scope.values, scope.api, scope.raw) == {}
    scope.api["Config"]["Env"] = [f"{key}={value}" for key, value in scope.values.items()]
    assert set(host.registered_targets(scope.values, scope.api, scope.raw)) == {second}
    assert host.registered_snapshot_targets(scope.values, scope.api, scope.raw) == set()
    scope.projection["state"] = "STAGED"
    scope.values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(scope.projection)
    scope.api["Config"]["Env"] = [f"{key}={value}" for key, value in scope.values.items()]
    assert host.registered_targets(scope.values, scope.api, scope.raw) == {}


def _exchange(server, request):
    """Run the actual server parser with a fragmented in-memory client stream."""
    peer = MagicMock()
    peer.recv.side_effect = [request[:5], request[5:], b""]
    result = bytearray()
    peer.sendall.side_effect = result.extend
    listener = Mock()

    def accept():
        if peer.__exit__.called:
            server.stopping.set()
            raise OSError()
        return peer, None

    listener.accept.side_effect = accept
    server.listener = listener
    server.stopping.clear()
    server.serve()
    return bytes(result)


@pytest.fixture
def running_host(host, scope, tmp_path, monkeypatch):
    # Load the real collaborators before installing host-only doubles. The
    # onboarding module imports read_ordinary and parse_env by value.
    from runtime_release import asset_store, c2_producer, config, core, onboarding

    assert onboarding.read_ordinary is core.read_ordinary

    root = tmp_path / "opt/remote-ops-platform/release"
    registry = tmp_path / "etc/remote-ops/environments/test"
    private = tmp_path / "etc/remote-ops/runtime/test"
    script = root / "scripts/vm-power-service.py"
    template = root / "templates/vm-power-compose.yml"
    for directory in (script.parent, template.parent, private / "vm-power", private / "secrets",
                      registry / "revisions"):
        directory.mkdir(parents=True)
    script.write_bytes(Path(host.__file__).read_bytes())
    template.write_bytes(b"fixture")
    (root / "SOURCE-COMMIT.txt").write_text("fixture")
    (root / "MANIFEST-SHA256.txt").write_text("".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root)}\n"
        for path in (template, script)
    ))
    token = private / "secrets/pve_vm_power_token"
    token.touch()
    read_token = private / "secrets/read-token"
    read_token.touch()
    targets = scope.raw | dict(
        token_file="/run/secrets/pve_vm_power_token", ca_file="/run/secrets/proxmox_ca_bundle.crt",
    )
    catalog = _record("desktop-901", "one.example.test", 3390) + _record(
        "desktop-902", "two.example.test", 3391
    )
    scope.reader = SimpleNamespace(
        loaded_catalog=lambda: (hashlib.sha256(catalog).hexdigest(), {"id": 1})
    )
    scope.store = asset_store.AssetStore("test", parent=tmp_path / "vault")
    scope.store.initialize()
    env = scope.values | dict(
        API_IMAGE="test-api", COMPOSE_PROJECT_NAME="test",
        APP_PROXMOX_API_BASE_URL=targets["base_url"],
        PROXMOX_API_TOKEN_FILE=str(read_token), GUACAMOLE_CONNECTION_CATALOG_HOST_PATH="catalog",
    )
    (root / ".env").write_text(json.dumps(env))
    source = dict(source_commit="fixture", version_root=str(root))
    scope.state = {
        registry / "active-deployment.json": source,
        registry / "current-config.json": {"revision": "test"},
        registry / "revisions/test.json": {"source": source, "values": env},
        private / "vm-power/targets.json": targets,
    }
    for path in scope.state:
        path.touch()

    class FixturePath(type(tmp_path)):
        def lstat(self):
            if self == token:
                return SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0, st_nlink=1)
            return super().lstat()

    def local_path(value):
        if isinstance(value, str) and value.startswith(("/opt/", "/etc/")):
            return FixturePath(tmp_path / value[1:])
        return Path(value)

    monkeypatch.setattr(host, "Path", local_path)
    monkeypatch.setattr(host, "__file__", str(script))
    monkeypatch.setattr(host, "os", SimpleNamespace(geteuid=lambda: 0, fchmod=lambda *_: None))
    monkeypatch.setattr(host, "sys", SimpleNamespace(path=[]))
    monkeypatch.setattr(host, "read_private", lambda path: scope.state[path])
    monkeypatch.setattr(host, "service", lambda *args, **kwargs: scope.api)
    monkeypatch.setattr(host, "docker", lambda *args: scope.api["Image"])
    monkeypatch.setattr(host, "configuration_read_lock", nullcontext)
    monkeypatch.setattr(asset_store, "AssetStore", lambda project: scope.store)
    monkeypatch.setattr(c2_producer, "DockerSourceReader", lambda *args, **kwargs: scope.reader)
    monkeypatch.setattr(config, "parse_env", json.loads)
    monkeypatch.setattr(core, "read_ordinary", lambda path, private: catalog)

    def start(server):
        scope.server = server
        return server

    def supervise(*args):
        worker = json.loads(args[7].read_bytes())
        assert worker["dynamic_rdp"] is True and worker["rdp_endpoints"] == {}
        assert worker["targets"] == targets["targets"]
        assert worker["snapshot_vm_ids"] == [901]

    monkeypatch.setattr(host.SnapshotAdmissionServer, "__enter__", start)
    monkeypatch.setattr(host.SnapshotAdmissionServer, "__exit__", lambda *_: None)
    monkeypatch.setattr(host, "supervise", supervise)
    host.main("test")
    return scope


def test_host_reads_published_address_without_restarting_or_changing_snapshot_grants(running_host):
    scope = running_host
    snapshot_target, power_only = [value.encode() for value in scope.digests]

    def exchange(request):
        return _exchange(scope.server, request)

    assert exchange(snapshot_target + b"\n") == b"1"
    assert exchange(power_only + b"\n") == b"0"
    assert json.loads(exchange(power_only + b"?")) == ["two.example.test", 3391]
    assert exchange(b"0" * 64 + b"?") == b"null\n"
    assert exchange(power_only + b"!") == b"0"
    previous = None
    for port in [4470, 4471]:
        operation = str(uuid4())
        changed = _record("desktop-902", "new.example.test", port)
        scope.store.stage("desktop-902", operation, changed)
        scope.store.publish("desktop-902", previous, operation)
        previous = operation
        assert json.loads(exchange(power_only + b"?")) == ["new.example.test", port]
        assert json.loads(exchange(snapshot_target + b"?")) == ["one.example.test", 3390]
        assert exchange(power_only + b"\n") == b"0"
        assert exchange(snapshot_target + b"\n") == b"1"
    (scope.store.records / (previous + ".bin")).write_bytes(b"invalid")
    assert not exchange(power_only + b"?")
    assert json.loads(exchange(snapshot_target + b"?")) == ["one.example.test", 3390]


@pytest.mark.parametrize(
    "drift", ["active-deployment", "current-config", "targets", "api", "catalog"]
)
def test_host_refuses_runtime_drift_before_returning_endpoint(running_host, drift):
    scope = running_host
    request = scope.digests[0].encode() + b"?"
    assert json.loads(_exchange(scope.server, request)) == ["one.example.test", 3390]
    if drift == "api":
        scope.api = scope.api | {"Id": "different"}
    elif drift == "catalog":
        scope.reader.loaded_catalog = lambda: ("0" * 64, {"id": 1})
    else:
        selected = next(path for path in scope.state if path.stem == drift)
        scope.state[selected] = {}
    assert _exchange(scope.server, request) in (b"", b"null\n")


@pytest.fixture
def worker(scope, monkeypatch):
    target = scope.config.targets[0]
    config = scope.config.model_copy(update={
        "dynamic_rdp": True,
        "rdp_endpoints": {target.instance_id: ("outdated.example.test", 3399)},
    })
    config.token_file.write_text("synthetic@pve!fixture=fixture")
    monkeypatch.setattr(power.ssl, "create_default_context", lambda **_: None)
    monkeypatch.setattr(power, "build_opener", lambda *_: None)
    scope.provider = power.PowerProvider(config)
    scope.calls = []
    scope.requests = []
    scope.replies = []

    def channel(family, kind):
        assert family == "unix" and kind == "stream"
        client = MagicMock()
        client.__enter__.return_value = client
        client.sendall.side_effect = scope.requests.append
        reply = scope.replies.pop(0)
        if isinstance(reply, Exception):
            client.connect.side_effect = reply
        else:
            client.makefile.return_value = io.BytesIO(reply)
        return client

    def connect(address, timeout):
        scope.calls.append(address)
        client = MagicMock()
        client.__enter__.return_value = client
        response = bytes.fromhex("030000130ed000000000000200080002000000")
        client.makefile.return_value = io.BytesIO(response)
        return client

    monkeypatch.setattr(power, "socket", SimpleNamespace(
        AF_UNIX="unix", SOCK_STREAM="stream", socket=channel, create_connection=connect,
    ))
    return scope


def test_worker_resolves_on_each_probe_and_rejects_an_unbound_target(worker):
    target = worker.config.targets[0]
    worker.replies.extend([b'["first.example.test",3395]\n', b'["second.example.test",3396]\n'])
    assert not worker.provider.rdp_ready(target.model_copy(update={"connection_id": "rebound"}))
    assert worker.provider.rdp_ready(target)
    assert worker.provider.rdp_ready(target)
    assert worker.requests == [(worker.digests[0] + "?").encode()] * 2
    assert worker.calls == [("first.example.test", 3395), ("second.example.test", 3396)]


@pytest.mark.parametrize("reply", [
    OSError("no host"), b"", b"null\n", b"1", b"invalid\n", b'["valid.example.test",3390]',
    b'["bad:host",3390]\n', b'["valid.example.test",true]\n', b'["valid.example.test",65536]\n',
    b'["valid.example.test",0]\n', b'["valid.example.test",3389,"extra"]\n',
])
def test_worker_never_falls_back_to_old_address_or_cached_endpoint(worker, reply):
    worker.replies.append(reply)
    assert not worker.provider.rdp_ready(worker.config.targets[0])
    assert not worker.calls
