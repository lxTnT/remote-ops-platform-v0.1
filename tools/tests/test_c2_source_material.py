"""Old source verification stays bound to original verified helper bytes."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError, canonical_bytes, sha256
from runtime_release.source_material import verify_bound_source
from runtime_release.operations import SubprocessActionAdapter, OperationPlan


def test_bound_old_source_uses_its_original_verifier_and_rejects_helper_changes(
    tmp_path, monkeypatch
):
    commit = "a" * 40
    version = {
        "source_commit": commit,
        "required_db_schemas": [{"service": "backend", "heads": ["20261003_0024"]}],
    }
    (tmp_path / "VERSION.json").write_bytes(canonical_bytes(version))
    package = tmp_path / "scripts/runtime_release"
    package.mkdir(parents=True)
    modules = {
        "__init__.py": b"",
        "core.py": b"",
        "layout.py": b"",
        "material.py": b"import json\nfrom types import SimpleNamespace\ndef verify_release(root,expected_source=None):\n return SimpleNamespace(version_record=json.loads((root/'VERSION.json').read_bytes()))\n",
    }
    for name, raw in modules.items():
        (package / name).write_bytes(raw)
    entries = {
        "VERSION.json": sha256((tmp_path / "VERSION.json").read_bytes()),
        **{
            "scripts/runtime_release/" + name: sha256(raw)
            for name, raw in modules.items()
        },
    }
    (tmp_path / "MANIFEST-SHA256.txt").write_text(
        "".join(digest + "  " + name + "\n" for name, digest in entries.items())
    )
    identity = SimpleNamespace(
        version_root=str(tmp_path),
        source_commit=commit,
        material_digest=sha256(canonical_bytes(version)),
    )
    monkeypatch.setattr(
        "runtime_release.source_material.resolve_layout",
        lambda *_, **__: SimpleNamespace(source_commit=commit),
    )
    # Unmanifested bytecode cannot enter the isolated original verifier import.
    (package / "__pycache__").mkdir()
    (package / "__pycache__/material.cpython-314.pyc").write_bytes(b"untrusted")
    assert verify_bound_source(tmp_path, identity).version_record == version
    (package / "material.py").write_bytes(modules["material.py"] + b"# changed\n")
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_HELPER_CHANGED"):
        verify_bound_source(tmp_path, identity)


def test_native_source_adapter_uses_bound_verifier_only_when_explicitly_attached(
    tmp_path, monkeypatch
):
    calls = []

    def verifier(root, expected_source=None):
        calls.append((root, expected_source))
        raise ReleaseError("SYNTHETIC_VERIFY_STOP")

    monkeypatch.setattr("runtime_release.material.verify_release", verifier)
    plan = OperationPlan(
        "synthetic",
        "deploy",
        "synthetic",
        "synthetic",
        "target",
        version_root=str(tmp_path),
        source_commit="a" * 40,
    )
    target = SubprocessActionAdapter(
        root=tmp_path, project="synthetic", control_script=tmp_path / "control.sh"
    )
    assert target.validate_deployment(plan, "before").status == "UNKNOWN"
    assert len(calls) == 1
    source_calls = []

    def original(root, expected_source=None):
        source_calls.append((root, expected_source))
        raise ReleaseError("SYNTHETIC_ORIGINAL_STOP")

    target.bound_source_material_verifier = original
    assert target.validate_deployment(plan, "before").status == "UNKNOWN"
    assert len(calls) == len(source_calls) == 1
