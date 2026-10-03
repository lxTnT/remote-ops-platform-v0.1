from __future__ import annotations

import importlib.util
import hashlib
import io
import json
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_entrypoint():
    path = TOOLS / "build-native-candidate.py"
    spec = importlib.util.spec_from_file_location("build_native_candidate", path)
    if spec is None or spec.loader is None:
        raise AssertionError("unable to load native entrypoint")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENTRYPOINT = load_entrypoint()
from native_build.contracts import BuildRequest, NativeBuildError, validate_request  # noqa: E402
from native_build.docker import DockerAdapter, DockerResult  # noqa: E402
from native_build.images import _validate_archive  # noqa: E402
from native_build.receipt import ReceiptJournal  # noqa: E402
from native_build.transaction import rename_noreplace, validate_final_view  # noqa: E402


class NativeBuildContractTests(unittest.TestCase):
    def test_archive_validation_checks_complete_graph_and_custom_tag(self) -> None:
        with TemporaryDirectory() as directory:
            archive_path = Path(directory) / "image.tar"
            image = "remote-ops/api:candidate-1"
            blobs: dict[str, bytes] = {}

            def add_blob(payload: bytes) -> str:
                digest = hashlib.sha256(payload).hexdigest()
                blobs[f"blobs/sha256/{digest}"] = payload
                return f"sha256:{digest}"

            config_digest = add_blob(json.dumps({"architecture": "amd64", "os": "linux"}).encode())
            layer_digest = add_blob(b"layer")
            image_manifest = json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "config": {"digest": config_digest},
                    "layers": [{"digest": layer_digest}],
                },
                separators=(",", ":"),
            ).encode()
            descriptor_digest = add_blob(image_manifest)
            repository, tag = image.rsplit(":", 1)
            index = json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": "application/vnd.oci.image.index.v1+json",
                    "manifests": [
                        {
                            "digest": descriptor_digest,
                            "annotations": {
                                "io.containerd.image.name": f"docker.io/{repository}:{tag}",
                                "org.opencontainers.image.ref.name": tag,
                            },
                        }
                    ],
                },
                separators=(",", ":"),
            ).encode()
            manifest = json.dumps(
                [{"Config": f"blobs/sha256/{config_digest[7:]}", "RepoTags": [image], "Layers": [f"blobs/sha256/{layer_digest[7:]}"]}],
                separators=(",", ":"),
            ).encode()
            with tarfile.open(archive_path, "w:") as stream:
                for name, payload in {**blobs, "manifest.json": manifest, "index.json": index}.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(payload)
                    stream.addfile(info, io.BytesIO(payload))
            identity = _validate_archive(archive_path, image, custom=True)
            self.assertEqual(identity["oci_descriptor"], descriptor_digest)

    def test_request_rejects_relative_output_and_tagged_baseline(self) -> None:
        request = BuildRequest(
            source_commit="a" * 40,
            image_tag="candidate-1",
            output_directory=Path("relative-output"),
            api_baseline_image="remote-ops/api:candidate-1",
            gateway_baseline_image="remote-ops/gateway:baseline",
            repository=Path.cwd(),
        )
        with self.assertRaises(NativeBuildError) as raised:
            validate_request(request)
        self.assertEqual(raised.exception.code, "OUTPUT_DIRECTORY_MUST_BE_ABSOLUTE")

        request = request.__class__(
            **{
                **request.__dict__,
                "output_directory": Path.cwd() / "out",
            }
        )
        with self.assertRaises(NativeBuildError) as raised:
            validate_request(request)
        self.assertEqual(raised.exception.code, "BASELINE_USES_OUTPUT_TAG")

    def test_request_rejects_dirty_source_before_execution(self) -> None:
        request = BuildRequest(
            source_commit="a" * 40,
            image_tag="candidate-1",
            output_directory=Path.cwd() / "out",
            api_baseline_image="remote-ops/api:baseline",
            gateway_baseline_image="remote-ops/gateway:baseline",
            repository=Path.cwd(),
        )
        with patch("native_build.contracts.git_status", return_value=(" M backend/app/main.py",)):
            with self.assertRaises(NativeBuildError) as raised:
                validate_request(request)
        self.assertEqual(raised.exception.code, "SOURCE_WORKTREE_DIRTY")

    def test_docker_adapter_requires_argument_vectors_and_preserves_order(self) -> None:
        calls: list[tuple[str, ...]] = []

        def fake_run(arguments, **kwargs):
            calls.append(tuple(arguments))
            return DockerResult(stdout="ok\n", stderr="", returncode=0)

        adapter = DockerAdapter(binary="docker", runner=fake_run)
        adapter.run(("create", "--network", "none", "image", "/bin/sh"))
        self.assertEqual(calls, [("docker", "create", "--network", "none", "image", "/bin/sh")])
        with self.assertRaises(TypeError):
            adapter.run("docker create image")  # type: ignore[arg-type]

    def test_receipt_write_is_atomic_and_records_unknown_without_false_success(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.json"
            journal = ReceiptJournal(path, run_id="1" * 32, source_commit="a" * 40)
            journal.record_phase("PLAN", "COMPLETE", input_digest="d" * 64)
            journal.record_phase("JAR", "UNKNOWN", primary_failure="COMMAND_TIMEOUT")
            journal.write()
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["phase_results"]["JAR"]["state"], "UNKNOWN")
            self.assertEqual(payload["status"], "UNKNOWN")
            self.assertNotIn(".tmp", "".join(item.name for item in Path(directory).iterdir()))

    def test_resume_requires_the_same_input_digest_and_snapshot(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.json"
            journal = ReceiptJournal(path, run_id="2" * 32, source_commit="a" * 40)
            journal.data["input_digest"] = "d" * 64
            journal.data["input_snapshot"] = {"baseline": "sha256:" + "1" * 64}
            journal.write()
            with self.assertRaises(NativeBuildError) as raised:
                journal.assert_resume_inputs(
                    run_id="2" * 32,
                    source_commit="a" * 40,
                    input_digest="e" * 64,
                    input_snapshot={"baseline": "sha256:" + "1" * 64},
                )
            self.assertEqual(raised.exception.code, "RESUME_INPUT_CHANGED")
            journal.assert_resume_inputs(
                run_id="2" * 32,
                source_commit="a" * 40,
                input_digest="d" * 64,
                input_snapshot={"baseline": "sha256:" + "1" * 64},
            )

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux renameat2")
    def test_rename_noreplace_does_not_replace_foreign_target(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            (source / "owned").write_text("owned", encoding="utf-8")
            target.mkdir()
            (target / "foreign").write_text("foreign", encoding="utf-8")
            with self.assertRaises(NativeBuildError) as raised:
                rename_noreplace(source, target)
            self.assertEqual(raised.exception.code, "OUTPUT_ALREADY_EXISTS")
            self.assertTrue((target / "foreign").exists())
            self.assertTrue((source / "owned").exists())

    def test_final_view_rejects_wrong_mode_owner_and_symlink(self) -> None:
        entries = [
            {"path": "/usr/local/bin/tool", "kind": "file", "mode": 0o777, "uid": 0, "gid": 0},
            {"path": "/usr/local/bin/link", "kind": "symlink", "mode": 0o555, "uid": 0, "gid": 0},
        ]
        with self.assertRaises(NativeBuildError) as raised:
            validate_final_view(entries, {"/usr/local/bin/tool": ("file", 0o555, 0, 0)})
        self.assertEqual(raised.exception.code, "FINAL_PERMISSION_MISMATCH")

    def test_entrypoint_plan_does_not_create_output(self) -> None:
        with TemporaryDirectory() as directory:
            output = Path(directory) / "candidate"
            argv = [
                "build-native-candidate.py",
                "--source-commit",
                "a" * 40,
                "--image-tag",
                "candidate-1",
                "--output-directory",
                str(output),
                "--api-baseline-image",
                "remote-ops/api:baseline",
                "--gateway-baseline-image",
                "remote-ops/gateway:baseline",
                "--plan",
            ]
            with patch.object(sys, "argv", argv):
                result = ENTRYPOINT.main()
            self.assertEqual(result, 0)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
