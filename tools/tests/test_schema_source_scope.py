"""Producer negatives use real registry/projection/service consumers at fixed seams."""

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release.config import CapabilityRule, ConfigRevision, CurrentConfigStore, RoleSnapshot, SourceIdentity
from runtime_release.core import ReleaseError, atomic_write, canonical_bytes, sha256
from runtime_release.operations import OperationPlan
from runtime_release.schema_native import LEGACY_API_IMAGE, LEGACY_COMMANDS, LEGACY_SOURCE, WRITERS, NativeSchemaTransition, SOURCE_HEAD, TARGET_HEAD
from test_runtime_release_config import role_snapshots, values

pytestmark = pytest.mark.skipif(os.name != "posix", reason="trusted root private registry")


@pytest.fixture
def producer(tmp_path, monkeypatch):
    root = tmp_path / "approved-source"
    root.mkdir()
    env = {"COMPOSE_PROJECT_NAME": "synthetic", "APP_MYSQL_DATABASE": "app_actual",
           "APP_MYSQL_USER": "app_user"}
    atomic_write(root / ".env", b"".join((k + "=" + v + "\n").encode() for k, v in env.items()))
    atomic_write(root / "docker-compose.yml", b"declared synthetic Compose boundary\n")
    image_config = {"Env": ["PATH=/usr/local/bin:/usr/bin:/bin"], "User": "",
                    "WorkingDir": "/workspace/backend", "Entrypoint": ["/usr/local/bin/remote-ops-app-entrypoint"],
                    "Labels": {"org.opencontainers.image.revision": LEGACY_SOURCE}}
    rendered = {"services": {}, "networks": {"db": {"name": "synthetic-db"}}, "volumes": {}, "secrets": {}}
    roles = role_snapshots(actual=True)
    for role, cmd in LEGACY_COMMANDS.items():
        environment = {"APP_DATABASE_NAME": "app_actual", "APP_DATABASE_USER": "app_user"}
        rendered["services"][role] = {"image": LEGACY_API_IMAGE, "command": cmd,
                                      "environment": environment, "networks": {"db": {}}, "volumes": []}
        roles[role] = RoleSnapshot.from_mapping(role, {"image": LEGACY_API_IMAGE,
            "environment": environment, "command": cmd, "user": None, "ports": [],
            "networks": [{"name": "db"}], "volumes": []})
    source = SourceIdentity(str(root), LEGACY_SOURCE, "a" * 64)
    static = values()
    static.pop("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", None)
    revision = ConfigRevision.from_values("approved-base", "synthetic", source, static, role_values=roles,
        capability_rules={"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED": CapabilityRule("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED")})
    store = CurrentConfigStore(tmp_path / "registry", environment="synthetic")
    store.bootstrap(revision)
    config_op = str(uuid4())
    stage = store.root / "journal" / config_op / "files"
    stage.mkdir(parents=True)
    compose_bytes = (root / "docker-compose.yml").read_bytes()
    render_bytes = canonical_bytes({"compose_text": compose_bytes.decode(),
                                   "role_values": {k: v.to_mapping() for k, v in revision.role_values.items()}})
    atomic_write(stage / "docker-compose.yml", compose_bytes)
    atomic_write(stage / "compose-render.json", render_bytes)
    atomic_write(stage / "metadata.json", canonical_bytes({
        "status": "PUBLISHED", "operation_id": config_op, "target_revision": revision.revision,
        "version_root": str(root), "source_commit": LEGACY_SOURCE,
        "compose_sha256": sha256(compose_bytes), "render_sha256": sha256(render_bytes)}))
    atomic_write(store.root / "journal" / (config_op + ".json"), canonical_bytes({
        "status": "COMMITTED", "effect_completed": True, "plan": {
            "kind": "config", "target_revision": revision.revision,
            "source_commit": LEGACY_SOURCE, "version_root": str(root)}}))
    # Explicit immutable-material and daemon seams; actual original verifier /
    # Compose-created a60 objects are exercised by the isolated native evidence.
    monkeypatch.setattr("runtime_release.source_material.verify_bound_source", lambda *a: None)
    monkeypatch.setattr("runtime_release.config.SubprocessComposeRenderer.render_json", lambda *a, **k: copy.deepcopy(rendered))
    spec = {"source": {"head": SOURCE_HEAD, "root": str(root), "source_commit": LEGACY_SOURCE, "image_id": LEGACY_API_IMAGE,
                       "compose_sha256": sha256((root / "docker-compose.yml").read_bytes()),
                       "semantic_env_sha256": sha256(canonical_bytes(env))}, "target": {"head": TARGET_HEAD}, "database": {}}
    op = str(uuid4())
    plan = OperationPlan(op, "deploy", "synthetic", "synthetic", "target", base_revision=revision.revision,
                         metadata={"schema_transition": spec})
    rows = {}
    for i, role in enumerate(WRITERS):
        cmd = LEGACY_COMMANDS.get(role, ["python"])
        rows[role] = {"Id": str(i + 1) * 64, "Image": LEGACY_API_IMAGE, "Mounts": [],
            "Config": {"Image": LEGACY_API_IMAGE, "Env": image_config["Env"] +
                       (["APP_DATABASE_NAME=app_actual", "APP_DATABASE_USER=app_user"] if role in LEGACY_COMMANDS else []),
                       "Entrypoint": image_config["Entrypoint"], "Cmd": cmd, "User": "",
                       "WorkingDir": image_config["WorkingDir"], "Labels": {
                           "com.docker.compose.project": "synthetic", "com.docker.compose.service": role,
                           "com.docker.compose.project.working_dir": str(root),
                           "com.docker.compose.project.config_files": str(root / "docker-compose.yml")}},
            "NetworkSettings": {"Networks": {"synthetic-db": {"NetworkID": "b" * 64}}},
            "HostConfig": {}, "State": {"Running": role != "proxmox-refresh-worker", "OOMKilled": False}}
    actions = {"recorder": 0, "stop": 0}
    def runner(argv, **kwargs):
        if argv[1] == "stop": actions["stop"] += 1; pytest.fail("stop must not be issued")
        if argv[1] == "ps":
            role = argv[-1].split("=")[-1]
            data = (rows[role]["Id"] + "\n").encode()
        elif argv[1] == "inspect":
            data = json.dumps([{"Id": LEGACY_API_IMAGE, "Config": image_config}] if argv[2] == LEGACY_API_IMAGE
                              else [next(r for r in rows.values() if r["Id"] == argv[2])]).encode()
        elif argv[1] == "exec": data = b"/usr/local/bin/python3.12\n"
        else: pytest.fail("unexpected daemon action")
        return subprocess.CompletedProcess(argv, 0, data, b"")
    n = NativeSchemaTransition(plan, store.root / "journal" / op / "schema-transition", runner=runner)
    n.assert_writer_inventory = lambda: None
    n._assert_disable_proof = lambda: "explicit disabled synthetic boundary"
    policy = {"version": 1, "approved_by": "PM", "contract": "A60_CONTROLLED_NON_GRACEFUL_QUIESCENCE_V1",
              "source_commit": LEGACY_SOURCE, "source_root": str(root), "environment": "synthetic",
              "project": "synthetic", "api_image_id": LEGACY_API_IMAGE, "roles": {
                  role: {"cmd": cmd, "entrypoint": image_config["Entrypoint"], "stop_signal": None,
                         "python_executable": "/usr/local/bin/python3.12"} for role, cmd in LEGACY_COMMANDS.items()}}
    atomic_write(store.root / "legacy-worker-stop-approval.json", canonical_bytes(policy))
    def recorder():
        actions["recorder"] += 1
        raise ReleaseError("TEST_APPROVED_RECORDER_BOUNDARY")
    n._start_stop_recorder = recorder
    return n, rows, actions


@pytest.mark.parametrize("mutation", ["creation_root", "config_files", "code_overlay", "working_dir", "sampled_compose"])
def test_source_scope_mutation_rejects_before_recorder_or_stop(producer, mutation):
    n, rows, actions = producer
    row = rows["sync-worker"]
    if mutation == "creation_root": row["Config"]["Labels"]["com.docker.compose.project.working_dir"] = "/unapproved"
    if mutation == "config_files": row["Config"]["Labels"]["com.docker.compose.project.config_files"] = "/unapproved/docker-compose.yml"
    if mutation == "code_overlay": row["Mounts"] = [{"Type": "bind", "Source": "/unapproved/code", "Destination": "/app/app", "RW": False}]
    if mutation == "working_dir": row["Config"]["WorkingDir"] = "/unapproved"
    if mutation == "sampled_compose":
        path = Path(n.spec["source"]["root"]) / "docker-compose.yml"
        atomic_write(path, b"unapproved changed Compose, then sampled into the plan\n")
        n.spec["source"]["compose_sha256"] = sha256(path.read_bytes())
    # Sampling the mutated object is deliberately permitted; it cannot grant scope.
    baseline = {"writers": {role: n.identity(r) for role, r in rows.items()}, "data_objects": {}}
    with pytest.raises(ReleaseError) as caught:
        n.stop_writers(baseline, parent_lock=SimpleNamespace(assert_valid=lambda: None))
    assert caught.value.code != "TEST_APPROVED_RECORDER_BOUNDARY"
    assert actions == {"recorder": 0, "stop": 0}
    assert not (n.directory / "writer-stop-intent.json").exists()


def test_exact_approved_projection_reaches_only_recorder_boundary(producer):
    n, rows, actions = producer
    baseline = {"writers": {role: n.identity(r) for role, r in rows.items()}, "data_objects": {}}
    with pytest.raises(ReleaseError, match="TEST_APPROVED_RECORDER_BOUNDARY"):
        n.stop_writers(baseline, parent_lock=SimpleNamespace(assert_valid=lambda: None))
    assert actions == {"recorder": 1, "stop": 0}


@pytest.mark.parametrize("mutation", [None, "old_root", "wrong_env", "overlay", "old_image", "stopped"])
def test_actual_target_role_reader_requires_exact_desired_scope(producer, mutation):
    from dataclasses import replace

    n, rows, actions = producer
    root = Path(n.spec["source"]["root"])
    n.spec["target"] = dict(n.spec["source"])
    n.plan = replace(n.plan, version_root=str(root), services=tuple(LEGACY_COMMANDS))
    (root / "offline-images").mkdir()
    atomic_write(root / "offline-images/MANIFEST.json", canonical_bytes([
        {"image": LEGACY_API_IMAGE, "image_id": LEGACY_API_IMAGE}
    ]))
    row = rows["sync-worker"]
    if mutation == "old_root":
        row["Config"]["Labels"]["com.docker.compose.project.working_dir"] = "/old"
    if mutation == "wrong_env":
        row["Config"]["Env"].append("APP_DATABASE_HOST=other-db")
    if mutation == "overlay":
        row["Mounts"] = [{"Type": "bind", "Source": "/foreign", "Destination": "/app/app", "RW": False}]
    if mutation == "old_image":
        row["Image"] = "sha256:" + "f" * 64
    if mutation == "stopped":
        row["State"]["Running"] = False
    if mutation is None:
        assert n.confirm_target_roles(True) == {"target_roles_verified": True}
    else:
        with pytest.raises(ReleaseError):
            n.confirm_target_roles(True)
    assert actions == {"recorder": 0, "stop": 0}
