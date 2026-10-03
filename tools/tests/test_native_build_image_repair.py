from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from native_build.contracts import OFFICIAL_IMAGES, NativeBuildError  # noqa: E402
from native_build.docker import DockerAdapter, DockerResult  # noqa: E402
from native_build.images import cleanup_stage_tags, export_archives, load_legacy_reference  # noqa: E402
from native_build.receipt import ReceiptJournal  # noqa: E402


SOURCE = "a" * 40


class OwnedDockerAdapterTests(unittest.TestCase):
    def test_run_owned_records_cid_lifecycle_and_cleans_exact_container(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            journal = ReceiptJournal(root / "journal.json", run_id="1" * 32, source_commit=SOURCE)
            calls: list[tuple[str, ...]] = []

            def runner(arguments, **kwargs):
                del kwargs
                calls.append(tuple(arguments))
                command = tuple(arguments[1:])
                if command[0] == "create":
                    return DockerResult(stdout="1" * 64 + "\n")
                if command[0] == "wait":
                    return DockerResult(stdout="0\n")
                if command[0] == "logs":
                    return DockerResult(stdout="container output\n")
                if command[0] == "container" and command[1] == "inspect":
                    return DockerResult(stdout=json.dumps([{"Id": "1" * 64, "State": {"Running": False, "ExitCode": 0}}]))
                return DockerResult(stdout="ok\n")

            adapter = DockerAdapter(binary="docker", runner=runner)
            adapter.bind_run(journal, root)
            result = adapter.run_owned(("--network", "none", "alpine:fixed", "/bin/true"), purpose="FIXTURE", timeout=30)
            self.assertEqual(result.returncode, 0)
            self.assertIn(("docker", "create", "--network", "none", "alpine:fixed", "/bin/true"), calls)
            self.assertIn(("docker", "start", "1" * 64), calls)
            self.assertIn(("docker", "wait", "1" * 64), calls)
            self.assertIn(("docker", "container", "inspect", "1" * 64), calls)
            self.assertIn(("docker", "logs", "1" * 64), calls)
            self.assertIn(("docker", "container", "rm", "-f", "1" * 64), calls)
            self.assertTrue(any(item.get("identity") == "1" * 64 for item in journal.data["owned_objects"]))
            self.assertTrue((root / "docker-command-receipts.jsonl").is_file())


class PlannedArchiveDocker:
    def __init__(self, root: Path, *, mismatch: bool = False) -> None:
        self.root = root
        self.mismatch = mismatch
        self.images: dict[str, dict[str, object]] = {}
        self.archives: dict[str, dict[str, bytes]] = {}
        for index, image in enumerate(
            ["remote-ops/api:candidate-1", "remote-ops/gateway:candidate-1", "remote-ops/frontend:candidate-1", *OFFICIAL_IMAGES]
        ):
            self._prepare(image, index)

    def _prepare(self, image: str, index: int) -> None:
        custom = image.startswith("remote-ops/")
        component = image.split("/", 1)[1].split(":", 1)[0] if custom else ""
        mode = "online" if component == "frontend" else "offline-rebase" if custom else "official"
        labels = {"org.opencontainers.image.revision": SOURCE, "com.remoteops.build.mode": mode} if custom else {}
        if component in {"api", "gateway"}:
            labels.update(
                {
                    "com.remoteops.build.baseline.image-id": "sha256:" + "b" * 64,
                    "com.remoteops.build.baseline.revision": "b" * 40,
                    "com.remoteops.build.baseline.reference": f"remote-ops/{component}:baseline",
                }
            )
        layer = (f"layer-{index}".encode(),)
        layer_payload = layer[0]
        layer_digest = hashlib.sha256(layer_payload).hexdigest()
        config = {
            "architecture": "amd64",
            "os": "linux",
            "config": {
                "Env": [],
                "User": "",
                "ExposedPorts": None,
                "Volumes": None,
                "Healthcheck": None,
                "StopSignal": None,
                "Shell": None,
                "OnBuild": None,
                "Entrypoint": None,
                "Cmd": None,
                "WorkingDir": "/",
                "Labels": labels,
            },
            "rootfs": {"type": "layers", "diff_ids": [f"sha256:{layer_digest}"]},
        }
        config_payload = json.dumps(config, separators=(",", ":")).encode()
        config_digest = hashlib.sha256(config_payload).hexdigest()
        image_manifest = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": f"sha256:{config_digest}", "size": len(config_payload)},
            "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": f"sha256:{layer_digest}", "size": len(layer_payload)}],
        }
        image_manifest_payload = json.dumps(image_manifest, separators=(",", ":")).encode()
        image_id = "sha256:" + hashlib.sha256(image_manifest_payload).hexdigest()
        canonical = f"docker.io/{image}" if "/" in image.split(":", 1)[0] else f"docker.io/library/{image}"
        annotations = {"io.containerd.image.name": canonical, "org.opencontainers.image.ref.name": image.rsplit(":", 1)[1]}
        index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": [{"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": image_id, "size": len(image_manifest_payload), "annotations": annotations}]}
        members = {
            f"blobs/sha256/{config_digest}": config_payload,
            f"blobs/sha256/{layer_digest}": layer_payload,
            f"blobs/sha256/{image_id[7:]}": image_manifest_payload,
            "index.json": json.dumps(index, separators=(",", ":")).encode(),
            "manifest.json": json.dumps([{"Config": f"blobs/sha256/{config_digest}", "RepoTags": [image], "Layers": [f"blobs/sha256/{layer_digest}"]}], separators=(",", ":")).encode(),
        }
        if custom:
            members["manifest.json"] = json.dumps([{"Config": f"blobs/sha256/{config_digest}", "RepoTags": [], "Layers": [f"blobs/sha256/{layer_digest}"]}], separators=(",", ":")).encode()
            index["manifests"][0]["annotations"] = {}
            members["index.json"] = json.dumps(index, separators=(",", ":")).encode()
        self.images[image] = {
            "Id": image_id,
            "Architecture": "amd64",
            "Os": "linux",
            "Config": config["config"],
            "RootFS": {"Type": "layers", "Layers": [f"sha256:{layer_digest}"]},
            "RepoDigests": [f"docker.io/{image}@sha256:" + "c" * 64] if not custom else [],
        }
        self.archives[image] = members

    def image_id(self, reference: str) -> str:
        if reference.startswith("sha256:"):
            return reference
        return str(self.images[reference]["Id"])

    def image_save(self, reference: str, output: Path, *, timeout: float | None = None) -> None:
        del timeout
        image = next(key for key, inspect in self.images.items() if inspect["Id"] == reference) if reference.startswith("sha256:") else reference
        members = self.archives[image]
        with tarfile.open(output, "w:") as stream:
            for name, payload in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                stream.addfile(info, io.BytesIO(payload))

    def image_inspect(self, reference: str) -> dict[str, object]:
        return self.images[reference]

    def image_present(self, reference: str) -> bool:
        return reference in self.images


class ImageRepairTests(unittest.TestCase):
    def _stages(self, docker: PlannedArchiveDocker) -> dict[str, dict[str, object]]:
        return {
            component: {
                "image_id": docker.image_id(f"remote-ops/{component}:candidate-1"),
                "tag_suffix": "candidate-1",
                "build_mode": "online" if component == "frontend" else "offline-rebase",
                "baseline_image_id": "sha256:" + "b" * 64 if component != "frontend" else "",
                "baseline_original_revision": "b" * 40 if component != "frontend" else "",
                "baseline_reference": f"remote-ops/{component}:baseline" if component != "frontend" else "",
                "inspect": docker.image_inspect(f"remote-ops/{component}:candidate-1"),
            }
            for component in ("api", "gateway", "frontend")
        }

    def test_manifest_is_readable_by_unchanged_consumer_and_has_eight_entries(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            docker = PlannedArchiveDocker(root)
            journal = ReceiptJournal(root / "journal.json", run_id="2" * 32, source_commit=SOURCE)
            official = {image: {"image_id": docker.image_id(image), "repo_digest": str(docker.images[image]["RepoDigests"][0]), "platform": "linux/amd64", "inspect": docker.images[image]} for image in OFFICIAL_IMAGES}
            rows = export_archives(docker, Path(__file__).parents[2], self._stages(docker), official, root / "stage", SOURCE, journal)
            self.assertEqual(len(rows), 8)
            consumer = Path(__file__).parents[2] / "deploy/p2-003/scripts/validate-image-provenance.sh"
            bash = shutil.which("bash") or ("C:/Program Files/Git/bin/bash.exe" if Path("C:/Program Files/Git/bin/bash.exe").exists() else None)
            if not bash:
                self.skipTest("Bash consumer unavailable")
            result = subprocess.run([bash, str(consumer), "manifest", str(root / "stage/MANIFEST.json"), SOURCE], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_archive_with_same_self_consistent_graph_but_wrong_planned_id_is_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            docker = PlannedArchiveDocker(root)
            docker.images["remote-ops/api:candidate-1"]["Id"] = "sha256:" + "f" * 64
            journal = ReceiptJournal(root / "journal.json", run_id="3" * 32, source_commit=SOURCE)
            stages = self._stages(docker)
            official = {image: {"image_id": docker.image_id(image), "repo_digest": str(docker.images[image]["RepoDigests"][0]), "platform": "linux/amd64", "inspect": docker.images[image]} for image in OFFICIAL_IMAGES}
            with self.assertRaises(NativeBuildError) as raised:
                export_archives(docker, Path(__file__).parents[2], stages, official, root / "stage", SOURCE, journal)
            self.assertEqual(raised.exception.code, "ARCHIVE_PLAN_MISMATCH")

    def test_partial_stage_cleanup_does_not_index_missing_components(self) -> None:
        with TemporaryDirectory() as directory:
            journal = ReceiptJournal(Path(directory) / "journal.json", run_id="4" * 32, source_commit=SOURCE)

            class Docker:
                def image_present(self, reference: str) -> bool:
                    return False

            self.assertEqual(cleanup_stage_tags(Docker(), {"api": {"stage_tag": "remote-ops/api:stage", "image_id": "sha256:" + "1" * 64}}, journal), [])

    def test_same_id_foreign_stage_tag_is_not_removed_without_owned_receipt(self) -> None:
        with TemporaryDirectory() as directory:
            journal = ReceiptJournal(Path(directory) / "journal.json", run_id="5" * 32, source_commit=SOURCE)

            class Docker:
                removed: list[str] = []

                def image_present(self, reference: str) -> bool:
                    return reference == "remote-ops/api:stage"

                def image_id(self, reference: str) -> str:
                    return "sha256:" + "1" * 64

                def image_remove(self, reference: str) -> None:
                    self.removed.append(reference)

            docker = Docker()
            self.assertEqual(cleanup_stage_tags(docker, {"api": {"stage_tag": "remote-ops/api:stage", "image_id": "sha256:" + "1" * 64}}, journal), [])
            self.assertEqual(docker.removed, [])

    def test_external_reference_hash_and_independent_baseline_roles(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-reference.json"
            document = {
                "schema_version": 1,
                "source_commit": SOURCE,
                "platform": "linux/amd64",
                "approval_id": "approval-fixture-1",
                "status": "APPROVED",
                "baseline_image_ids": {"api": "sha256:" + "1" * 64, "gateway": "sha256:" + "2" * 64},
                "reference_image_ids": {"api": "sha256:" + "3" * 64, "gateway": "sha256:" + "4" * 64, "frontend": "sha256:" + "5" * 64},
                "components": {
                    component: {"/usr/local/bin/tool": {"kind": "file", "mode": 0o555, "uid": 0, "gid": 0, "sha256": "a" * 64}}
                    for component in ("api", "gateway", "frontend")
                },
                "source_evidence_sha256": "b" * 64,
            }
            payload = (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode()
            path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            reference = load_legacy_reference(path, digest, SOURCE)
            self.assertNotEqual(reference.baseline_image_ids["api"], reference.reference_image_ids["api"])
            path.write_bytes(payload + b"tampered")
            with self.assertRaises(NativeBuildError) as raised:
                load_legacy_reference(path, digest, SOURCE)
            self.assertEqual(raised.exception.code, "LEGACY_REFERENCE_HASH_MISMATCH")
