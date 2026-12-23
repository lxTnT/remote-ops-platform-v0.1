from __future__ import annotations

import hashlib
import json
import sys
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release import asset_store
from runtime_release.application import ASSET_STORE_PROFILE, RuntimeApplication, _asset_store_roles
from runtime_release.config import RoleSnapshot, SourceIdentity, VolumeReference
from runtime_release.core import ReleaseError, canonical_bytes

PROJECT = "synthetic"
BASE = (
    b"connection.demo.protocol=rdp\n"
    b"connection.demo.parameter.hostname=test.invalid\n"
    b"connection.demo.parameter.port=3389\n"
    b"connection.demo.parameter.username=synthetic\n"
    b"connection.demo.parameter.password=placeholder-before\n"
    b"connection.demo.parameter.security=nla\n"
)
UPDATED = BASE.replace(b"placeholder-before", b"placeholder-after")


def _role():
    return RoleSnapshot(
        "guacamole", {}, volumes=(VolumeReference("guac-transfer", "/transfer", True),),
        bind_refs=("guac-transfer:/transfer:ro",),
    )


def _private(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


def _revision(root, dynamic, raw=BASE):
    root.mkdir()
    version = {
        "static_materials_profile": ASSET_STORE_PROFILE if dynamic else "flat-v2-vm-power-v1",
        "source_commit": "a" * 40 if dynamic else "b" * 40,
    }
    _private(root / "VERSION.json", canonical_bytes(version))
    _private(root / "catalog", raw)
    values = {"COMPOSE_PROJECT_NAME": PROJECT, "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH": "catalog"}
    _private(root / ".env", "".join(f"{key}={value}\n" for key, value in values.items()).encode())
    roles = _asset_store_roles({"guacamole": _role()}, PROJECT, enabled=dynamic)
    return SimpleNamespace(
        source=SourceIdentity(str(root), version["source_commit"],
                              hashlib.sha256(canonical_bytes(version)).hexdigest()),
        values=values, role_values=roles,
    )


def _guard(previous, target, *, services=("guacamole",)):
    material = SimpleNamespace(version_record=json.loads(
        (Path(target.source.version_root) / "VERSION.json").read_bytes()
    ))
    application = object.__new__(RuntimeApplication)
    application._require_asset_store_transition(previous, target, material, services)


@pytest.fixture
def store(tmp_path, monkeypatch):
    pytest.importorskip("cryptography.hazmat.primitives.ciphers.aead")
    fixture = asset_store.AssetStore(PROJECT, parent=tmp_path / "test-store")
    fixture.initialize()
    monkeypatch.setattr(asset_store, "AssetStore", lambda project: fixture if project == PROJECT else None)
    return fixture


def _publish(store, raw, previous=None):
    version = str(uuid.uuid4())
    store.stage("demo", version, raw)
    store.publish("demo", previous, version)
    return version


def test_asset_overlay_projects_only_fixed_read_only_mounts_and_round_trips():
    original = {"guacamole": _role(), "api": RoleSnapshot("api", {})}
    migrated = _asset_store_roles(original, PROJECT, enabled=True)
    assert migrated["api"] is original["api"]
    assert migrated["guacamole"].volumes[0] == original["guacamole"].volumes[0]
    assert migrated["guacamole"].volumes[1:] == (
        VolumeReference("/var/lib/remote-ops/asset-configs/synthetic/records",
                        "/run/remote-ops/assets", True, "bind"),
        VolumeReference("/var/lib/remote-ops/asset-configs/synthetic/key",
                        "/run/secrets/remote_ops_asset_key", True, "bind"),
    )
    assert _asset_store_roles(migrated, PROJECT, enabled=True) == migrated
    assert _asset_store_roles(migrated, PROJECT, enabled=False) == original
    first, second = migrated["guacamole"].volumes[1:]
    for wrong in ((first,), (first, first), (first, replace(second, read_only=False)),
                  (replace(first, source="/other"), second)):
        with pytest.raises(ReleaseError, match="DEPLOY_ASSET_MOUNTS_INVALID"):
            _asset_store_roles({"guacamole": replace(_role(), volumes=wrong)}, PROJECT, enabled=True)
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_MOUNTS_INVALID"):
        _asset_store_roles({**original, "api": replace(original["api"], volumes=(first,))},
                           PROJECT, enabled=True)


def test_initial_install_upgrade_and_empty_downgrade(tmp_path, store):
    old = _revision(tmp_path / "before", False)
    new = _revision(tmp_path / "after", True)
    _guard(None, new)
    _guard(old, new)
    _guard(new, old)
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_SERVICE_REQUIRED"):
        _guard(old, new, services=("api",))
    store.index_file.unlink()
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_STORE_UNVERIFIED"):
        _guard(None, new)
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_STORE_UNVERIFIED"):
        _guard(new, old)
    _guard(old, old)


def test_downgrade_requires_exact_export_and_rechecks_before_switch(tmp_path, store):
    new = _revision(tmp_path / "current", True)
    old = _revision(tmp_path / "retained", False)
    operation = _publish(store, UPDATED)
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_ROLLBACK_EXPORT_REQUIRED"):
        _guard(new, old)
    exported = asset_store.merged_catalog(store, BASE)
    assert exported == UPDATED
    _private(tmp_path / "retained/catalog", exported)
    _guard(new, old)
    _guard(old, new)
    _publish(store, BASE.replace(b"before", b"later"), operation)
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_ROLLBACK_EXPORT_REQUIRED"):
        _guard(new, old)
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_SOURCE_UNVERIFIED"):
        _guard(old, new)


def test_broken_record_and_config_drift_block_both_directions(tmp_path, store):
    previous = _revision(tmp_path / "current", True)
    new = _revision(tmp_path / "next", True)
    old = _revision(tmp_path / "retained", False, UPDATED)
    operation = _publish(store, UPDATED)
    _guard(previous, new)
    _private(tmp_path / "next/.env",
             b"COMPOSE_PROJECT_NAME=synthetic\nGUACAMOLE_CONNECTION_CATALOG_HOST_PATH=other\n")
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_INPUT_CHANGED"):
        _guard(previous, new)
    (store.records / (operation + ".bin")).write_bytes(b"corrupt")
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_STORE_UNVERIFIED"):
        _guard(previous, old)
    with pytest.raises(ReleaseError, match="DEPLOY_ASSET_STORE_UNVERIFIED"):
        _guard(previous, previous)


def test_apply_refuses_prepared_downgrade_after_asset_changes(tmp_path, store, monkeypatch):
    previous = _revision(tmp_path / "current", True)
    old = _revision(tmp_path / "rollback", False, UPDATED)
    first = _publish(store, UPDATED)
    _guard(previous, old)
    _publish(store, BASE.replace(b"before", b"later"), first)
    old.fingerprint = "planned"
    root = tmp_path / "rollback"
    (root / "config").mkdir()
    _private(root / "config/CONFIGURED.json",
             b'{"target_revision":"rollback","revision_fingerprint":"planned"}')
    _private(root / "docker-compose.yml", b"services: {}\n")
    application = object.__new__(RuntimeApplication)
    application._complete_material_required = True
    application.store = SimpleNamespace(
        current=lambda: SimpleNamespace(revision="current"),
        read_revision={"current": previous, "rollback": old}.__getitem__,
    )
    monkeypatch.setattr(application, "_validate_target_layout", lambda *args: SimpleNamespace(
        version_record={"static_materials_profile": "flat-v2-vm-power-v1"}))
    monkeypatch.setattr(application, "_require_registration_staged_for_guacamole", lambda services: None)
    plan = SimpleNamespace(
        kind="deploy", base_revision="current", target_revision="rollback", version_root=str(root),
        services=("guacamole",), metadata={
            "profile": "retained-rollback",
            "target_env_sha256": hashlib.sha256((root / ".env").read_bytes()).hexdigest(),
            "target_compose_sha256": hashlib.sha256((root / "docker-compose.yml").read_bytes()).hexdigest(),
        },
    )
    outcome = application._validate_operation_inputs(plan)
    assert outcome.status == "UNKNOWN"
    assert outcome.code == "DEPLOY_ASSET_ROLLBACK_EXPORT_REQUIRED"
