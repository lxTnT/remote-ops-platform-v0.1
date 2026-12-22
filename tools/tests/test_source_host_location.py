"""Synthetic Docker inventory, no daemon or database access."""
import json
import tempfile
from types import SimpleNamespace

import pytest

from runtime_release import operations as op
from runtime_release.config import _render_env_text, parse_env
from runtime_release.legacy import HOST_FIELDS
from runtime_release.schema_native import NativeSchemaTransition


@pytest.mark.parametrize("fault", ["none", "role", "network", "target", "drift"])
def test_old_host_preflight_after_restart(tmp_path, monkeypatch, fault):
    old, desired, objects = {}, {}, {}
    net = {"Id": "a"*64, "Name": "db", "Containers": {}}
    objects[net["Id"]] = net
    spec = {"mode": "app_upgrade", "source": {"root": "old"}, "gateway": {}}
    for i, (role, key) in enumerate(HOST_FIELDS.items(), 1):
        cid = str(i)*64
        ip = f"192.0.2.{i}"
        old[key] = f"mysql+pymysql://192.0.2.9:3306/db{i}"
        desired[key] = f"mysql+pymysql://{ip}:3306/db{i}"
        net["Containers"][cid] = {"IPv4Address": ip+"/24"}
        row = objects[cid] = {
            "Id": cid, "Image": "immutable", "State": {"Running": True},
            "Config": {"Labels": {"com.docker.compose.service": role,
                                  "com.docker.compose.project": "test"}},
            "NetworkSettings": {"Networks": {"db": {"NetworkID": net["Id"], "IPAddress": ip}}},
        }
        (spec if role == "app-mysql" else spec["gateway"])["database"] = NativeSchemaTransition.identity(row)
    if fault == "role":
        row["Config"]["Labels"]["com.docker.compose.service"] = "other"
    if fault == "network":
        net["Containers"][cid]["IPv4Address"] = "192.0.2.8/24"
    if fault == "target":
        desired[key] = old[key]
    raw = _render_env_text(desired).encode()
    (tmp_path/".env").write_bytes(raw)
    spec["target"] = {"root": str(tmp_path), "env_sha256": op.sha256(raw)}
    plan = SimpleNamespace(metadata={"schema_transition": spec}, version_root="old", project="test")
    monkeypatch.setattr(op.subprocess, "run", lambda args, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps([objects[args[-1]]])))
    # Windows lacks Linux /run and private-file semantics. Only replace filesystem I/O.
    factory = tempfile.TemporaryDirectory
    monkeypatch.setattr(tempfile, "TemporaryDirectory", lambda **kw: factory(dir=tmp_path))
    monkeypatch.setattr(op, "atomic_write", lambda p, data, **kw: p.write_bytes(data))
    monkeypatch.setattr(op, "read_ordinary", lambda p, **kw: p.read_bytes())
    def check():
        with op._source_host_check(plan, "before", old, "docker", {}) as argv:
            assert fault in ("none", "drift")
            assert parse_env(op.Path(argv[-2])) == desired
            if fault == "drift":
                row["State"]["Running"] = False
    if fault == "none":
        check()
    else:
        with pytest.raises(op.ReleaseError, match="DB_LOCATION_"):
            check()
    assert (tmp_path/".env").read_bytes() == raw
