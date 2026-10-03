from __future__ import annotations

import hashlib
import json
import sys
import subprocess
from pathlib import Path

import pytest

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from native_build.contracts import NativeBuildError, digest_json  # noqa: E402
from native_build.images import _metadata_probe_script, validate_legacy_metadata  # noqa: E402
from native_build.receipt import PHASES, ReceiptJournal  # noqa: E402
from native_build.transaction import verify_owner_marker, write_owner_marker  # noqa: E402


def test_transferred_owner_requires_private_identity_and_original_marker(tmp_path):
    stage, final = tmp_path / "stage", tmp_path / "output"
    stage.mkdir()
    marker = write_owner_marker(stage, "1" * 32)
    identity = stage.stat()
    marker_hash = hashlib.sha256(marker.read_bytes()).hexdigest()
    stage.rename(final)  # fixture: Linux no-replace is a separate gate
    with pytest.raises(NativeBuildError):
        verify_owner_marker(final, "1" * 32)
    verify_owner_marker(final, "1" * 32, transferred_from=stage,
                        directory_identity=(identity.st_dev, identity.st_ino), marker_sha256=marker_hash)
    with pytest.raises(NativeBuildError):
        verify_owner_marker(final, "1" * 32, transferred_from=stage,
                            directory_identity=(identity.st_dev, identity.st_ino + 1), marker_sha256=marker_hash)
    (final / ".native-build-owner").unlink()
    verify_owner_marker(final, "1" * 32, transferred_from=stage,
                        directory_identity=(identity.st_dev, identity.st_ino), marker_sha256=marker_hash,
                        allow_removed_after_transfer=True)


def test_only_explicit_verified_publication_resolution_closes_unknown(tmp_path):
    journal = ReceiptJournal(tmp_path / "journal.json", run_id="1" * 32, source_commit="a" * 40)
    for phase in PHASES[:-1]:
        journal.record_phase(phase, "COMPLETE")
    journal.data["publication_state"] = "published"
    journal.record_phase("PUBLISH", "UNKNOWN", primary_failure={"code": "OUTPUT_PARENT_FSYNC_FAILED"})
    journal.set_cleanup("COMPLETE")
    journal.record_phase("PUBLISH", "COMPLETE")
    assert journal.status == "UNKNOWN"
    evidence = {"directory_verified": True, "artifacts_verified": True,
                "final_tags_verified": True, "owned_cleanup_complete": True}
    with pytest.raises(NativeBuildError):
        journal.resolve_publication(output=str(tmp_path), evidence={**evidence, "artifacts_verified": False})
    journal.resolve_publication(output=str(tmp_path), evidence=evidence)
    assert journal.status == "COMPLETE"
    assert journal.data["resolutions"][0]["previous"]["state"] == "UNKNOWN"
    assert journal.data["resolutions"][0]["previous"]["primary_failure"]["code"] == "OUTPUT_PARENT_FSYNC_FAILED"
    journal.set_cleanup("PENDING", failures=["new-finalization-error"])
    assert journal.status == "BUILT_WITH_CLEANUP_PENDING"


def test_generated_manifest_semantics_are_real_and_normal_source_stays_byte_bound():
    path = "/usr/local/share/remote-ops/backend-source-manifest.json"
    document = {"source_commit": "a" * 40, "files": {"app/main.py": "b" * 64}}
    row = {"path": path, "kind": "file", "mode": 0o644, "uid": 0, "gid": 0,
           "sha256": "c" * 64, "semantic_sha256": digest_json(document)}
    expected = {path: {**row, "sha256": "d" * 64}}
    validate_legacy_metadata([row], expected)
    with pytest.raises(NativeBuildError):
        validate_legacy_metadata([{**row, "semantic_sha256": "e" * 64}], expected)
    source = {**row, "path": "/workspace/backend/app/main.py"}
    with pytest.raises(NativeBuildError):
        validate_legacy_metadata([source], {source["path"]: {**source, "sha256": None}})
    assert digest_json(json.loads(json.dumps(document, indent=2))) == row["semantic_sha256"]


def test_metadata_probe_executes_canonical_json_hash(tmp_path, monkeypatch):
    import native_build.images as images
    path = tmp_path / "source-manifest.json"
    document = {"source_commit": "a" * 40, "files": {"app/example.py": "b" * 64}}
    path.write_text(json.dumps(document, indent=4), encoding="utf-8")
    monkeypatch.setattr(images, "GENERATED_MANIFESTS", frozenset({str(path)}))
    result = subprocess.run([sys.executable, "-c", _metadata_probe_script([str(path)])], capture_output=True, text=True, check=True)
    row = json.loads(result.stdout)[0]
    assert row["semantic_sha256"] == digest_json(document)
    assert row["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
