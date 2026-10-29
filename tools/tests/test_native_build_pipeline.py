from __future__ import annotations

import hashlib
import io
import json
import sys
import subprocess
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from native_build.contracts import MAVEN_DIGEST_REFERENCE, OFFICIAL_IMAGES, NativeBuildError  # noqa: E402
from native_build.docker import DockerResult  # noqa: E402
from native_build.images import cleanup_stage_tags, export_archives, load_legacy_reference, publish_tags, validate_legacy_metadata  # noqa: E402
from native_build.images import LegacyReference  # noqa: E402
from native_build.jar import MavenBuilder  # noqa: E402
from native_build.pipeline import NativeCandidateBuilder  # noqa: E402
import native_build.pipeline as pipeline  # noqa: E402
from native_build.receipt import ReceiptJournal  # noqa: E402


class StrictArchiveDocker:
    _last_instance: "StrictArchiveDocker | None" = None

    def __init__(self, root: Path, *, tagged_custom: bool = False, drift_official: bool = False) -> None:
        StrictArchiveDocker._last_instance = self
        self.root = root
        self.tagged_custom = tagged_custom
        self.drift_official = drift_official
        self.calls: list[tuple[str, str]] = []
        self.ids = {
            "remote-ops/api": "sha256:" + "1" * 64,
            "remote-ops/gateway": "sha256:" + "2" * 64,
            "remote-ops/frontend": "sha256:" + "3" * 64,
            **{image: "sha256:" + format(index + 10, "x") * 64 for index, image in enumerate(OFFICIAL_IMAGES)},
        }
        self.planned: dict[str, dict[str, object]] = {}
        self._observed: dict[str, int] = {}

    def prepare_planned(self) -> None:
        for index, image in enumerate(self.ids):
            output = self.root / f".planned-{index}.tar"
            archive_image = image if image in OFFICIAL_IMAGES else f"{image}:candidate-1"
            self._write_archive(output, archive_image, custom=image.startswith("remote-ops/"))
            planned = self.planned.pop(archive_image)
            self.planned[image] = planned
            self.ids[image] = str(planned["Id"])
            output.unlink(missing_ok=True)

    def _key(self, reference: str) -> str:
        if reference.startswith("sha256:"):
            return next(key for key, value in self.ids.items() if value == reference)
        return reference

    def image_id(self, reference: str) -> str:
        self.calls.append(("inspect", reference))
        key = self._key(reference)
        count = self._observed.get(key, 0)
        self._observed[key] = count + 1
        if self.drift_official and key == "mysql:8.4" and count >= 1:
            return "sha256:" + "f" * 64
        return self.ids[key]

    def image_save(self, reference: str, output: Path, *, timeout: float | None = None) -> None:
        del timeout
        self.calls.append(("save", reference))
        key = self._key(reference)
        image = key if key in OFFICIAL_IMAGES else key + ":candidate-1"
        self._write_archive(output, image, custom=key.startswith("remote-ops/"))

    def _write_archive(self, output: Path, image: str, *, custom: bool) -> None:
        blobs: dict[str, bytes] = {}

        def add_blob(payload: bytes) -> str:
            digest = hashlib.sha256(payload).hexdigest()
            blobs[f"blobs/sha256/{digest}"] = payload
            return f"sha256:{digest}"

        layer_digest = add_blob(b"layer")
        config = {"Labels": {"org.opencontainers.image.revision": "a" * 40} if custom else {}, "Env": ["FIXTURE=" + image]}
        rootfs = {"type": "layers", "diff_ids": [layer_digest]}
        config_digest = add_blob(json.dumps({"architecture": "amd64", "os": "linux", "config": config, "rootfs": rootfs}).encode())

        def descriptor(digest, media_type):
            return {"digest": digest, "mediaType": media_type, "size": len(blobs["blobs/sha256/" + digest[7:]])}
        image_manifest = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": descriptor(config_digest, "application/vnd.oci.image.config.v1+json"),
                "layers": [descriptor(layer_digest, "application/vnd.oci.image.layer.v1.tar")],
            },
            separators=(",", ":"),
        ).encode()
        descriptor_digest = add_blob(image_manifest)
        self.planned[image] = {"Id": descriptor_digest, "Architecture": "amd64", "Os": "linux", "Config": config, "RootFS": {"Type": "layers", "Layers": [layer_digest]}}
        repository, tag = image.rsplit(":", 1)
        annotations = (
            {}
            if custom and self.tagged_custom
            else {
                "io.containerd.image.name": f"docker.io/{repository if '/' in repository else 'library/' + repository}:{tag}",
                "org.opencontainers.image.ref.name": tag,
            }
            if not custom
            else {}
        )
        index = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": [{**descriptor(descriptor_digest, "application/vnd.oci.image.manifest.v1+json"), "annotations": annotations}],
            },
            separators=(",", ":"),
        ).encode()
        repo_tags = [image] if not custom else (["remote-ops/api:old"] if self.tagged_custom else [])
        manifest = json.dumps(
            [{"Config": f"blobs/sha256/{config_digest[7:]}", "RepoTags": repo_tags, "Layers": [f"blobs/sha256/{layer_digest[7:]}"]}],
            separators=(",", ":"),
        ).encode()
        with tarfile.open(output, "w:") as stream:
            for name, payload in {**blobs, "manifest.json": manifest, "index.json": index}.items():
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                stream.addfile(info, io.BytesIO(payload))


def stage_results(docker: StrictArchiveDocker | None = None) -> dict[str, dict[str, object]]:
    docker = docker or StrictArchiveDocker._last_instance
    if docker is None:
        raise AssertionError("stage fixture requires a StrictArchiveDocker instance")
    docker.prepare_planned()
    return {
        component: {
            "image_id": docker.ids[f"remote-ops/{component}"],
            "tag_suffix": "candidate-1",
            "build_mode": "offline-rebase" if component != "frontend" else "offline",
            "baseline_image_id": "",
            "baseline_original_revision": "",
            "baseline_reference": "",
            "stage_tag": f"remote-ops/{component}:native-stage-1",
            "inspect": docker.planned[f"remote-ops/{component}"],
        }
        for component, index in (("api", 1), ("gateway", 2), ("frontend", 3))
    }


def official_results(docker: StrictArchiveDocker) -> dict[str, dict[str, str]]:
    return {
        image: {
            "image_id": docker.ids[image],
            "repo_digest": f"docker.io/{image}@sha256:" + "a" * 64,
            "platform": "linux/amd64",
            "inspect": docker.planned[image],
        }
        for image in OFFICIAL_IMAGES
    }


class NativeExportPipelineTests(unittest.TestCase):
    def test_custom_save_helper_validate_and_final_hash_sequence(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            docker = StrictArchiveDocker(root)
            repository = Path(__file__).parents[2]
            journal = ReceiptJournal(root / "journal.json", run_id="1" * 32, source_commit="a" * 40)
            output = root / "stage"
            rows = export_archives(docker, repository, stage_results(docker), official_results(docker), output, "a" * 40, journal)
            self.assertEqual(len(rows), 8)
            self.assertEqual(
                [reference for operation, reference in docker.calls if operation == "save"][:3],
                [docker.ids["remote-ops/api"], docker.ids["remote-ops/gateway"], docker.ids["remote-ops/frontend"]],
            )
            for row in rows:
                archive = output / str(row["archive"])
                self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), row["sha256"])
            custom_manifest = json.loads(tarfile.open(output / "remote-ops_api_candidate-1-linux-amd64.tar").extractfile("manifest.json").read())
            self.assertEqual(custom_manifest[0]["RepoTags"], ["remote-ops/api:candidate-1"])

    def test_tagged_custom_archive_is_rejected_by_existing_helper(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            docker = StrictArchiveDocker(root, tagged_custom=True)
            journal = ReceiptJournal(root / "journal.json", run_id="2" * 32, source_commit="a" * 40)
            with self.assertRaises(NativeBuildError) as raised:
                export_archives(docker, Path(__file__).parents[2], stage_results(docker), official_results(docker), root / "stage", "a" * 40, journal)
            self.assertEqual(raised.exception.code, "ARCHIVE_REWRITE_FAILED")

    def test_official_identity_drift_is_rejected_after_save_preflight(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            docker = StrictArchiveDocker(root, drift_official=True)
            journal = ReceiptJournal(root / "journal.json", run_id="3" * 32, source_commit="a" * 40)
            with self.assertRaises(NativeBuildError) as raised:
                export_archives(docker, Path(__file__).parents[2], stage_results(docker), official_results(docker), root / "stage", "a" * 40, journal)
            self.assertEqual(raised.exception.code, "IMAGE_INPUT_DRIFT")

    def test_partial_tag_publication_preserves_external_object_and_cleanup_pending(self) -> None:
        class TagDocker:
            def __init__(self) -> None:
                self.tags: dict[str, str] = {}
                self.removed: list[str] = []

            def run(self, arguments, *, check=True, timeout=None):
                del timeout
                reference = str(arguments[-1])
                if arguments[:2] == ("image", "inspect") and reference in self.tags:
                    return DockerResult(stdout="present", returncode=0)
                if arguments[:2] == ("image", "inspect"):
                    return DockerResult(stderr="no such image", returncode=1)
                return DockerResult()

            def image_tag(self, source: str, target: str) -> None:
                if target.endswith("gateway:candidate-1"):
                    raise NativeBuildError("DOCKER_TAG_EXTERNAL_REPLACEMENT", "external race")
                self.tags[target] = source

            def image_id(self, reference: str) -> str:
                if reference not in self.tags:
                    raise NativeBuildError("IMAGE_INSPECT_FAILED", "missing")
                return "sha256:" + ("1" if reference.endswith("api:candidate-1") else "9") * 64

            def image_present(self, reference: str) -> bool:
                return reference in self.tags

            def image_remove(self, reference: str) -> None:
                self.removed.append(reference)
                self.tags.pop(reference, None)

        docker = TagDocker()
        with TemporaryDirectory() as directory:
            journal = ReceiptJournal(Path(directory) / "journal.json", run_id="4" * 32, source_commit="a" * 40)
            with self.assertRaises(NativeBuildError):
                publish_tags(
                    docker,
                    {
                        "remote-ops/api:candidate-1": ("remote-ops/api:stage", "sha256:" + "1" * 64),
                        "remote-ops/gateway:candidate-1": ("remote-ops/gateway:stage", "sha256:" + "2" * 64),
                    },
                    journal,
                )
            self.assertIn("remote-ops/api:candidate-1", docker.tags)
            docker.tags["remote-ops/api:native-stage-4"] = "foreign"
            journal.record_owned(
                "image",
                "remote-ops/api:native-stage-4",
                image_id="sha256:" + "1" * 64,
                component="api",
            )
            failures = cleanup_stage_tags(
                docker,
                {"api": {"stage_tag": "remote-ops/api:native-stage-4", "image_id": "sha256:" + "1" * 64}, "gateway": {"stage_tag": "remote-ops/gateway:native-stage-4", "image_id": "sha256:" + "2" * 64}, "frontend": {"stage_tag": "remote-ops/frontend:native-stage-4", "image_id": "sha256:" + "3" * 64}},
                journal,
            )
            self.assertTrue(failures)
            self.assertEqual(journal.data["cleanup_state"], "PENDING")
            self.assertNotIn("remote-ops/api:native-stage-4", docker.removed)

    def test_unknown_maven_wait_keeps_container_for_state_review(self) -> None:
        class TimeoutDocker:
            def __init__(self) -> None:
                self.removed = False
                self.image = "sha256:" + "a" * 64

            def image_present(self, reference: str) -> bool:
                return reference == MAVEN_DIGEST_REFERENCE

            def image_inspect(self, reference: str) -> dict[str, object]:
                return {"Id": self.image, "Architecture": "amd64", "Os": "linux", "RepoDigests": [MAVEN_DIGEST_REFERENCE]}

            def volume_present(self, name: str) -> bool:
                return True

            def container_create(self, arguments) -> str:
                return "b" * 64

            def container_start(self, identifier: str) -> None:
                del identifier

            def container_wait(self, identifier: str) -> int:
                del identifier
                raise NativeBuildError("COMMAND_TIMEOUT", "sensitive internal detail")

            def container_inspect(self, identifier: str):
                del identifier
                return {}

            def container_remove(self, identifier: str, *, force=True, check=False):
                del identifier, force, check
                self.removed = True
                return DockerResult()

        with TemporaryDirectory() as directory:
            docker = TimeoutDocker()
            journal = ReceiptJournal(Path(directory) / "journal.json", run_id="5" * 32, source_commit="a" * 40)
            with self.assertRaises(NativeBuildError):
                MavenBuilder(docker, journal).build(Path(directory), "a" * 40, "5" * 32)
            self.assertEqual(journal.data["status"], "UNKNOWN")
            self.assertEqual(journal.data["phase_results"]["JAR"]["state"], "UNKNOWN")
            self.assertFalse(docker.removed)

    def test_legacy_metadata_reference_is_required_and_exact(self) -> None:
        with TemporaryDirectory() as directory:
            context = Path(directory)
            descriptor = context / "reference.json"
            descriptor.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "source_commit": "a" * 40,
                        "platform": "linux/amd64",
                        "approval_id": "fixture-approval",
                        "status": "PENDING_REFERENCE",
                        "baseline_image_ids": {"api": "sha256:" + "1" * 64, "gateway": "sha256:" + "2" * 64},
                        "reference_image_ids": {
                            "api": "sha256:" + "3" * 64,
                            "gateway": "sha256:" + "4" * 64,
                            "frontend": "sha256:" + "5" * 64,
                        },
                        "components": {"api": {"/usr/local/bin/tool": {}}, "gateway": {"/usr/local/bin/tool": {}}, "frontend": {"/usr/local/bin/tool": {}}},
                        "source_evidence_sha256": "f" * 64,
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(NativeBuildError) as raised:
                load_legacy_reference(descriptor, hashlib.sha256(descriptor.read_bytes()).hexdigest(), "a" * 40)
            self.assertEqual(raised.exception.code, "LEGACY_REFERENCE_MISSING")

            reference = {
                "/usr/local/bin/tool": {
                    "kind": "file",
                    "mode": 0o555,
                    "uid": 0,
                    "gid": 0,
                    "sha256": "b" * 64,
                }
            }
            rows = [{"path": "/usr/local/bin/tool", "kind": "file", "mode": 0o555, "uid": 0, "gid": 0, "sha256": "b" * 64}]
            validate_legacy_metadata(rows, reference)
            with self.assertRaises(NativeBuildError) as raised:
                validate_legacy_metadata([{**rows[0], "sha256": "c" * 64}], reference)
            self.assertEqual(raised.exception.code, "LEGACY_METADATA_MISMATCH")

    def test_orchestration_fixture_runs_receipt_export_publish_with_strict_adapter(self) -> None:
        """Exercise pipeline orchestration with bounded stage/rename seams.

        Real source freezing, receipts, export validation, publication result
        handling and resume checks remain in the call path; Maven/image stages
        and the Linux-only rename primitive are explicit fixture seams.
        """
        class PipelineDocker(StrictArchiveDocker):
            def __init__(self, root: Path, source_commit: str) -> None:
                super().__init__(root)
                self.source_commit = source_commit
                self.tags: dict[str, str] = {}
                self.prepare_planned()
                self.ids.update({
                    "remote-ops/api:baseline": "sha256:" + "4" * 64,
                    "remote-ops/gateway:baseline": "sha256:" + "5" * 64,
                })

            def run(self, arguments, *, check=True, timeout=None):
                del check, timeout
                if arguments and arguments[0] == "version":
                    return DockerResult(stdout="29.7.2\n")
                if tuple(arguments[:2]) == ("image", "inspect"):
                    reference = str(arguments[-1])
                    if reference in self.tags or reference in self.ids:
                        return DockerResult(stdout="present", returncode=0)
                    return DockerResult(stderr="no such image", returncode=1)
                return DockerResult()

            def image_present(self, reference: str) -> bool:
                return reference in self.tags or reference in self.ids

            def image_inspect(self, reference: str) -> dict[str, object]:
                image_id = self.image_id(reference)
                if reference in {"remote-ops/api:baseline", "remote-ops/gateway:baseline"}:
                    return {
                        "Id": image_id,
                        "Architecture": "amd64",
                        "Os": "linux",
                        "Config": {"Labels": {"org.opencontainers.image.revision": self.source_commit}},
                    }
                if reference in OFFICIAL_IMAGES:
                    return {
                        **self.planned[reference],
                        "Architecture": "amd64",
                        "Os": "linux",
                        "RepoDigests": [f"docker.io/{reference}@sha256:" + "a" * 64],
                    }
                return {"Id": image_id, "Architecture": "amd64", "Os": "linux", "Config": {"Labels": {}}}

            def image_id(self, reference: str) -> str:
                if reference in self.tags:
                    return self.tags[reference]
                return super().image_id(reference)

            def image_tag(self, source: str, target: str) -> None:
                self.tags[target] = self.image_id(source)

            def image_remove(self, reference: str) -> None:
                self.tags.pop(reference, None)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source_commit = subprocess.run(["git", "-C", str(Path(__file__).parents[2]), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            docker = PipelineDocker(root, source_commit)
            reference_path = root / "approved-reference.json"
            reference_document = {
                "schema_version": 1,
                "source_commit": source_commit,
                "platform": "linux/amd64",
                "approval_id": "fixture-approval",
                "status": "APPROVED",
                "baseline_image_ids": {"api": "sha256:" + "4" * 64, "gateway": "sha256:" + "5" * 64},
                "reference_image_ids": {
                    "api": "sha256:" + "6" * 64,
                    "gateway": "sha256:" + "7" * 64,
                    "frontend": "sha256:" + "8" * 64,
                },
                "components": {
                    component: {
                        "/usr/local/bin/tool": {
                            "kind": "file",
                            "mode": 0o555,
                            "uid": 0,
                            "gid": 0,
                            "sha256": "a" * 64,
                        }
                    }
                    for component in ("api", "gateway", "frontend")
                },
                "source_evidence_sha256": "f" * 64,
            }
            reference_path.write_text(json.dumps(reference_document, sort_keys=True), encoding="utf-8")
            reference_sha256 = hashlib.sha256(reference_path.read_bytes()).hexdigest()
            request = pipeline.BuildRequest(
                source_commit=source_commit,
                image_tag="candidate-1",
                output_directory=root / "candidate",
                api_baseline_image="remote-ops/api:baseline",
                gateway_baseline_image="remote-ops/gateway:baseline",
                repository=Path(__file__).parents[2],
                legacy_reference=reference_path,
                legacy_reference_sha256=reference_sha256,
            )
            jar_file = root / "fake.jar"
            jar_file.write_bytes(b"jar")
            legacy = LegacyReference(
                path=reference_path,
                approval_id="fixture-approval",
                platform="linux/amd64",
                source_commit=source_commit,
                baseline_image_ids={"api": "sha256:" + "4" * 64, "gateway": "sha256:" + "5" * 64},
                reference_image_ids={"api": "sha256:" + "6" * 64, "gateway": "sha256:" + "7" * 64, "frontend": "sha256:" + "8" * 64},
                components=reference_document["components"],
                source_evidence_sha256="f" * 64,
                descriptor_sha256="f" * 64,
            )

            def fake_jar(self, production_root, commit, run_id):
                del commit, run_id
                output = production_root / "target" / "remote-ops-guacamole-extension-0.1.0.jar"
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(jar_file.read_bytes())
                result = {"path": str(output), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(), "surefire_tests": 125, "surefire_skipped": 0, "reports": 1}
                self.journal.record_artifact(kind="jar", **result)
                return result

            def fake_component(self, component, baseline, context, stage_tag):
                del baseline, context
                image_id = {"api": "sha256:" + "1" * 64, "gateway": "sha256:" + "2" * 64}[component]
                docker.ids[f"remote-ops/{component}"] = image_id
                docker.tags[stage_tag] = image_id
                self.journal.record_owned("image", stage_tag, image_id=image_id, component=component)
                preview = root / f"preview-{component}.tar"
                docker._write_archive(preview, f"remote-ops/{component}:candidate-1", custom=True)
                inspect = docker.planned[f"remote-ops/{component}:candidate-1"]
                preview.unlink(missing_ok=True)
                return {"component": component, "image": f"remote-ops/{component}", "stage_tag": stage_tag, "image_id": image_id, "platform": "linux/amd64", "source_commit": source_commit, "build_mode": "offline-rebase", "baseline_image_id": "", "baseline_original_revision": "", "baseline_reference": "", "inspect": inspect}

            def fake_frontend(self, context, stage_tag):
                del context
                image_id = "sha256:" + "3" * 64
                docker.ids["remote-ops/frontend"] = image_id
                docker.tags[stage_tag] = image_id
                self.journal.record_owned("image", stage_tag, image_id=image_id, component="frontend")
                preview = root / "preview-frontend.tar"
                docker._write_archive(preview, "remote-ops/frontend:candidate-1", custom=True)
                inspect = docker.planned["remote-ops/frontend:candidate-1"]
                preview.unlink(missing_ok=True)
                return {"component": "frontend", "image": "remote-ops/frontend", "stage_tag": stage_tag, "image_id": image_id, "platform": "linux/amd64", "source_commit": source_commit, "build_mode": "online", "inspect": inspect}

            def move_noreplace(source: Path, target: Path, *, owner_run_id: str) -> None:
                del owner_run_id
                source.rename(target)

            builder = NativeCandidateBuilder(request, docker=docker)
            with patch.object(pipeline, "prepare_rebase_context", return_value=object()), patch.object(pipeline, "load_legacy_reference", return_value=legacy), patch.object(pipeline, "resolve_frontend_toolchain", return_value={"node": "fixture-node", "npm": "fixture-npm"}), patch.object(pipeline.MavenBuilder, "build", fake_jar), patch.object(pipeline.RebasedImageBuilder, "build_component", fake_component), patch.object(pipeline.FrontendImageBuilder, "build", fake_frontend), patch.object(pipeline.NativeCandidateBuilder, "_toolchain_snapshot", return_value={"python": "3.14", "docker_server": "29.7.2", "node": "MISSING", "npm": "MISSING"}), patch.object(pipeline, "rename_noreplace", move_noreplace), patch.object(pipeline, "verify_owner_marker", side_effect=lambda directory, run_id: directory / ".native-build-owner"):
                result = builder.execute()
            self.assertEqual(result["status"], "COMPLETE")
            self.assertTrue((request.output_directory / "result.json").is_file())
            self.assertEqual(len(json.loads((request.output_directory / "MANIFEST.json").read_text(encoding="utf-8"))), 8)
            self.assertTrue(all("native-stage" not in tag for tag in docker.tags))
            self.assertEqual(set(docker.tags), {"remote-ops/api:candidate-1", "remote-ops/gateway:candidate-1", "remote-ops/frontend:candidate-1"})
            resumed_request = pipeline.BuildRequest(
                source_commit=source_commit,
                image_tag="candidate-1",
                output_directory=request.output_directory,
                api_baseline_image="remote-ops/api:baseline",
                gateway_baseline_image="remote-ops/gateway:baseline",
                repository=Path(__file__).parents[2],
                legacy_reference=reference_path,
                legacy_reference_sha256=reference_sha256,
                resume_run=builder.run_id,
            )
            resumed = NativeCandidateBuilder(resumed_request, docker=docker)
            with patch.object(pipeline, "load_legacy_reference", return_value=legacy), patch.object(pipeline.NativeCandidateBuilder, "_toolchain_snapshot", return_value={"python": "3.14", "docker_server": "29.7.2", "node": "MISSING", "npm": "MISSING"}), patch.object(pipeline.MavenBuilder, "build", side_effect=AssertionError("resume rebuilt JAR")), patch.object(pipeline.RebasedImageBuilder, "build_component", side_effect=AssertionError("resume rebuilt image")), patch.object(pipeline.FrontendImageBuilder, "build", side_effect=AssertionError("resume rebuilt frontend")):
                with patch.object(pipeline, "resolve_frontend_toolchain", return_value={"node": None, "npm": None}):
                    resumed_result = resumed.execute()
            self.assertEqual(resumed_result["status"], "COMPLETE")
            archive = next(request.output_directory.glob("remote-ops_api_*.tar"))
            archive.write_bytes(b"tampered")
            changed = NativeCandidateBuilder(resumed_request, docker=docker)
            with patch.object(pipeline, "load_legacy_reference", return_value=legacy), patch.object(pipeline.NativeCandidateBuilder, "_toolchain_snapshot", return_value={"python": "3.14", "docker_server": "29.7.2", "node": "MISSING", "npm": "MISSING"}):
                with self.assertRaises(NativeBuildError) as raised:
                    with patch.object(pipeline, "resolve_frontend_toolchain", return_value={"node": None, "npm": None}):
                        changed.execute()
            self.assertEqual(raised.exception.code, "RESUME_OUTPUT_CHANGED")


if __name__ == "__main__":
    unittest.main()
