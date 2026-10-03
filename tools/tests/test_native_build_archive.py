from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from native_build.archive import validate_archive  # noqa: E402
from native_build.contracts import NativeBuildError  # noqa: E402


def make_archive(root: Path, shape: str, *, broken: str | None = None) -> tuple[Path, str, dict[str, object]]:
    blobs: dict[str, bytes] = {}

    def add(payload: bytes) -> str:
        digest = hashlib.sha256(payload).hexdigest()
        blobs[f"blobs/sha256/{digest}"] = payload
        return f"sha256:{digest}"

    layer_buffer = io.BytesIO()
    with tarfile.open(fileobj=layer_buffer, mode="w:") as layer:
        entry = tarfile.TarInfo("fixture")
        entry.size = 1
        layer.addfile(entry, io.BytesIO(b"x"))
    layer_id = add(layer_buffer.getvalue())
    config = {"architecture": "amd64", "os": "linux", "config": {}, "rootfs": {"type": "layers", "diff_ids": [layer_id]}}
    config_payload = json.dumps(config, separators=(",", ":")).encode()
    config_id = add(config_payload)

    def descriptor(digest: str, media_type: str, **extra: object) -> dict[str, object]:
        payload = blobs[f"blobs/sha256/{digest[7:]}"]
        return {"digest": digest, "size": len(payload), "mediaType": media_type, **extra}

    manifest = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": descriptor(config_id, "application/vnd.oci.image.config.v1+json"),
        "layers": [descriptor(layer_id, "application/vnd.oci.image.layer.v1.tar")],
    }
    manifest_id = add(json.dumps(manifest, separators=(",", ":")).encode())
    image = "nginx:1.27-alpine"
    annotations = {
        "io.containerd.image.name": "docker.io/library/nginx:1.27-alpine",
        "org.opencontainers.image.ref.name": "1.27-alpine",
    }
    if shape == "nested":
        nested = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [descriptor(manifest_id, "application/vnd.oci.image.manifest.v1+json", platform={"os": "linux", "architecture": "amd64"})],
        }
        nested_id = add(json.dumps(nested, separators=(",", ":")).encode())
        index = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [descriptor(nested_id, "application/vnd.oci.image.index.v1+json", annotations=annotations)],
        }
        root_id = nested_id
    elif shape == "direct":
        index = {**manifest, **descriptor(manifest_id, "application/vnd.oci.image.manifest.v1+json", annotations=annotations)}
        root_id = manifest_id
    else:
        raise AssertionError(shape)
    legacy = [{"Config": f"blobs/sha256/{config_id[7:]}", "RepoTags": [image], "Layers": [f"blobs/sha256/{layer_id[7:]}"]}]
    if broken == "missing-layer":
        blobs.pop(f"blobs/sha256/{layer_id[7:]}", None)
    if broken == "platform":
        if shape == "nested":
            index["manifests"] = index["manifests"]
            nested["manifests"][0]["platform"] = {"os": "linux", "architecture": "arm64"}
            nested_payload = json.dumps(nested, separators=(",", ":")).encode()
            blobs[f"blobs/sha256/{nested_id[7:]}"] = nested_payload
    if broken == "unknown-root":
        index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.layout.v1+json", "manifests": []}
    path = root / f"{shape}.tar"
    with tarfile.open(path, "w:") as output:
        members = {**blobs, "manifest.json": json.dumps(legacy, separators=(",", ":")).encode(), "index.json": json.dumps(index, separators=(",", ":")).encode()}
        for name, payload in members.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(payload)
            output.addfile(entry, io.BytesIO(payload))
    planned = {"Id": root_id, "Architecture": "amd64", "Os": "linux", "Config": {}, "RootFS": {"Type": "layers", "Layers": [layer_id]}}
    return path, image, planned


class ArchiveValidationTests(unittest.TestCase):
    def test_direct_and_nested_official_shapes_match_consumer_semantics(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for shape in ("direct", "nested"):
                archive, image, planned = make_archive(root, shape)
                result = validate_archive(archive, image, custom=False, planned=planned)
                self.assertEqual(result["oci_descriptor"], planned["Id"])

    def test_missing_plan_and_graph_errors_fail_closed(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive, image, planned = make_archive(root, "direct")
            with self.assertRaises(NativeBuildError) as raised:
                validate_archive(archive, image, custom=False, planned=None)
            self.assertEqual(raised.exception.code, "ARCHIVE_PLAN_MISSING")
            with self.assertRaises(NativeBuildError):
                validate_archive(archive, image, custom=False, planned={"Id": planned["Id"], "RootFS": planned["RootFS"]})
            broken, broken_image, broken_planned = make_archive(root, "nested", broken="unknown-root")
            with self.assertRaises(NativeBuildError):
                validate_archive(broken, broken_image, custom=False, planned=broken_planned)

    def test_blob_size_layer_and_platform_mismatch_are_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive, image, planned = make_archive(root, "direct", broken="missing-layer")
            with self.assertRaises(NativeBuildError):
                validate_archive(archive, image, custom=False, planned=planned)
            nested, nested_image, nested_planned = make_archive(root, "nested", broken="platform")
            with self.assertRaises(NativeBuildError):
                validate_archive(nested, nested_image, custom=False, planned=nested_planned)


if __name__ == "__main__":
    unittest.main()
