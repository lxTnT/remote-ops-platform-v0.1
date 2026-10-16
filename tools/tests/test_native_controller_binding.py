"""Explicit code/material/parent descriptor validation, no native operation."""

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError, atomic_write, canonical_bytes, sha256
from runtime_release.source_material import verify_native_controller_binding
from runtime_release.locks import DEFAULT_HIGH_LOCK_PATH, DEFAULT_CONTROL_LOCK_PATH

pytestmark = pytest.mark.skipif(os.name != "posix", reason="root private immutable source")


@pytest.mark.parametrize("change", [None, "script_sha", "material_source", "material_script", "parent_plan", "high_lock", "missing_source", "descriptor_mode"])
def test_descriptor_rejects_any_other_code_material_or_parent(tmp_path, change):
    root = tmp_path / "controller"
    names = ["tools/remoteops.py", "tools/runtime_release/core.py", "tools/runtime_release/operations.py",
             "tools/runtime_release/schema_transition.py", "tools/runtime_release/schema_native.py",
             "tools/runtime_release/source_material.py", "deploy/p2-003/scripts/proxmox-refresh-control.sh"]
    files = []
    import hashlib
    for name in names:
        p = root / name
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = ("synthetic byte-pinned " + name).encode()
        atomic_write(p, data)
        mode = "100755" if name.endswith(".sh") else "100644"
        p.chmod(0o755 if mode == "100755" else 0o644)
        files.append({"path": name, "mode": mode, "bytes": len(data), "sha256": sha256(data),
                      "git_blob": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()})
    manifest = tmp_path / "source-manifest.json"
    atomic_write(manifest, canonical_bytes({"source": "f" * 40, "files": files}))
    material = tmp_path / "business"
    (material / "scripts").mkdir(mode=0o700, parents=True)
    original = material / "scripts/proxmox-refresh-control.sh"
    atomic_write(original, b"original immutable native")
    atomic_write(material / "VERSION.json", canonical_bytes({"source_commit": "a" * 40}))
    mm = material / "MANIFEST-SHA256.txt"
    atomic_write(mm, (sha256(original.read_bytes()) + "  scripts/proxmox-refresh-control.sh\n").encode())
    op = str(uuid4())
    parent = tmp_path / (op + ".json")
    plan = {"version_root": str(material), "source_commit": "a" * 40}
    atomic_write(parent, canonical_bytes({"operation_id": op, "high_lock_path": str(DEFAULT_HIGH_LOCK_PATH), "plan": plan}))
    desc = {"version": 1, "approved_by": "PM", "contract": "C2_NATIVE_CONTROLLER_MATERIAL_V1",
            "controller_root": str(root), "controller_source": "f" * 40,
            "controller_manifest": str(manifest), "controller_manifest_sha256": sha256(manifest.read_bytes()),
            "native_script_sha256": sha256((root / names[-1]).read_bytes()),
            "material_root": str(material), "material_source": "a" * 40,
            "material_manifest_sha256": sha256(mm.read_bytes()), "material_native_script_sha256": sha256(original.read_bytes()),
            "high_lock_path": str(DEFAULT_HIGH_LOCK_PATH), "control_lock_path": str(DEFAULT_CONTROL_LOCK_PATH),
            "parent_journal": str(parent), "operation_id": op, "plan_sha256": sha256(canonical_bytes(plan)),
            "native_invocation_id": str(uuid4())}
    if change == "script_sha": desc["native_script_sha256"] = "0" * 64
    if change == "material_source": desc["material_source"] = "b" * 40
    if change == "material_script": desc["material_native_script_sha256"] = "0" * 64
    if change == "parent_plan": desc["plan_sha256"] = "0" * 64
    if change == "high_lock": desc["high_lock_path"] = "/unapproved.lock"
    if change == "missing_source": (root / names[0]).unlink()
    path = tmp_path / "binding.private.json"
    atomic_write(path, canonical_bytes(desc))
    if change == "descriptor_mode": path.chmod(0o644)
    if change is None:
        assert verify_native_controller_binding(path, script=root / names[-1], parent_journal=parent) == desc
    else:
        with pytest.raises((ReleaseError, OSError)):
            verify_native_controller_binding(path, script=root / names[-1], parent_journal=parent)
