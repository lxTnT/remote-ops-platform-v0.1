from __future__ import annotations

import importlib.util
import errno
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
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
from native_build.contracts import BuildRequest, NativeBuildError, serialize_error, validate_request  # noqa: E402
from native_build.docker import DockerAdapter, DockerResult  # noqa: E402
from native_build.images import _validate_archive, inspect_patched_guacd  # noqa: E402
from native_build.receipt import ReceiptJournal  # noqa: E402
from native_build.source import freeze_source, verify_frozen_source  # noqa: E402
from native_build.transaction import rename_noreplace, validate_final_view  # noqa: E402
import native_build.transaction as transaction  # noqa: E402


class NativeBuildContractTests(unittest.TestCase):
    def test_patched_guacd_preflight_requires_exact_id_tag_and_provenance(self) -> None:
        commit = "1f664e08feae6e7d15d8146b78acab2e6fb470ae"
        patch_digest = "a" * 64
        stock_id, patched_id = "sha256:" + "b" * 64, "sha256:" + "c" * 64
        tag = "remote-ops/guacd:v0.18.1-rc.1"
        labels = {
            "org.opencontainers.image.revision": commit,
            "org.remoteops.guacd.shared-drive.patch-sha256": patch_digest,
            "org.remoteops.guacd.base-image-id": stock_id,
        }
        image = {
            "Id": patched_id, "Os": "linux", "Architecture": "amd64",
            "Config": {"Labels": labels}, "RepoTags": [tag],
        }
        docker = DockerAdapter()
        with patch.object(docker, "image_inspect", return_value=image):
            result = inspect_patched_guacd(docker, tag, patched_id, patch_digest, {"image_id": stock_id})
            self.assertEqual(result["build_mode"], "guacd-patched")
            self.assertEqual(result["baseline_image_id"], stock_id)
            with self.assertRaisesRegex(NativeBuildError, "identity or labels"):
                inspect_patched_guacd(docker, tag, stock_id, patch_digest, {"image_id": stock_id})
            with self.assertRaisesRegex(NativeBuildError, "identity or labels"):
                inspect_patched_guacd(docker, tag, patched_id, "d" * 64, {"image_id": stock_id})

    def test_archive_validation_checks_complete_graph_and_custom_tag(self) -> None:
        with TemporaryDirectory() as directory:
            archive_path = Path(directory) / "image.tar"
            image = "remote-ops/api:candidate-1"
            blobs: dict[str, bytes] = {}

            def add_blob(payload: bytes) -> str:
                digest = hashlib.sha256(payload).hexdigest()
                blobs[f"blobs/sha256/{digest}"] = payload
                return f"sha256:{digest}"

            layer_digest = add_blob(b"layer")
            config = {"Labels": {"org.opencontainers.image.revision": "a" * 40}}
            config_digest = add_blob(json.dumps({"architecture": "amd64", "os": "linux", "config": config, "rootfs": {"type": "layers", "diff_ids": [layer_digest]}}).encode())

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
            repository, tag = image.rsplit(":", 1)
            index = json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": "application/vnd.oci.image.index.v1+json",
                    "manifests": [
                        {
                            **descriptor(descriptor_digest, "application/vnd.oci.image.manifest.v1+json"),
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
            identity = _validate_archive(archive_path, image, custom=True, planned={"Id": descriptor_digest, "Architecture": "amd64", "Os": "linux", "Config": config, "RootFS": {"Type": "layers", "Layers": [layer_digest]}})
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

    def test_resume_rechecks_owned_source_bytes_and_rejects_path_escape(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            repository = root / "repo"
            repository.mkdir()
            subprocess.run(["git", "-C", str(repository), "init", "--quiet"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.name", "fixture"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.email", "fixture@example.invalid"], check=True)
            (repository / "tracked.txt").write_text("source\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "tracked.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "--quiet", "-m", "fixture"], check=True)
            source_commit = subprocess.run(
                ["git", "-C", str(repository), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
            ).stdout.strip()
            run_root = root / ".run"
            run_root.mkdir()
            frozen = freeze_source(repository, source_commit, run_root, "3" * 32)
            verified = verify_frozen_source(
                root=frozen.root,
                context=frozen.context,
                archive=frozen.archive,
                run_root=run_root,
                run_id="3" * 32,
                source_commit=source_commit,
                source_digest=frozen.source_digest,
                archive_digest=frozen.archive_digest,
            )
            self.assertEqual(verified.source_digest, frozen.source_digest)
            (frozen.context / "tracked.txt").write_text("tampered\n", encoding="utf-8")
            with self.assertRaises(NativeBuildError) as raised:
                verify_frozen_source(
                    root=frozen.root,
                    context=frozen.context,
                    archive=frozen.archive,
                    run_root=run_root,
                    run_id="3" * 32,
                    source_commit=source_commit,
                    source_digest=frozen.source_digest,
                    archive_digest=frozen.archive_digest,
                )
            self.assertEqual(raised.exception.code, "RESUME_SOURCE_CHANGED")
            with self.assertRaises(NativeBuildError) as raised:
                verify_frozen_source(
                    root=frozen.root,
                    context=frozen.context,
                    archive=frozen.archive,
                    run_root=root / ".other-run",
                    run_id="3" * 32,
                    source_commit=source_commit,
                    source_digest=frozen.source_digest,
                    archive_digest=frozen.archive_digest,
                )
            self.assertEqual(raised.exception.code, "RESUME_SOURCE_INVALID")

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

    def test_rename_noreplace_rejects_foreign_empty_file_and_symlink(self) -> None:
        for kind in ("empty-directory", "file", "symlink"):
            with self.subTest(kind=kind), TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "source"
                target = root / "target"
                source.mkdir()
                (source / "owned").write_text("owned", encoding="utf-8")
                if kind == "empty-directory":
                    target.mkdir()
                elif kind == "file":
                    target.write_text("foreign", encoding="utf-8")
                else:
                    try:
                        target.symlink_to(source, target_is_directory=True)
                    except OSError:
                        self.skipTest("symlinks unavailable on this Windows host")
                with self.assertRaises(NativeBuildError) as raised:
                    rename_noreplace(source, target)
                expected_code = "OUTPUT_ALREADY_EXISTS" if sys.platform.startswith("linux") else "OUTPUT_ATOMIC_NOREPLACE_UNAVAILABLE"
                self.assertEqual(raised.exception.code, expected_code)
                self.assertTrue(source.exists())

    def test_rename_noreplace_rejects_unsupported_and_race_without_losing_source(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            (source / "owned").write_text("owned", encoding="utf-8")
            with patch.object(transaction, "_libc_renameat2", side_effect=NativeBuildError("OUTPUT_ATOMIC_NOREPLACE_UNAVAILABLE", "unsupported")):
                with self.assertRaises(NativeBuildError) as raised:
                    rename_noreplace(source, target)
            self.assertEqual(raised.exception.code, "OUTPUT_ATOMIC_NOREPLACE_UNAVAILABLE")
            self.assertTrue((source / "owned").exists())

            if not sys.platform.startswith("linux"):
                self.skipTest("race injection requires the Linux directory-FD syscall path")

            def race_libc():
                def rename(_source_fd, _source_name, _target_fd, _target_name, _flags):
                    target.mkdir()
                    return -1

                return rename

            with patch.object(transaction, "_libc_renameat2", side_effect=race_libc), patch.object(transaction.ctypes, "get_errno", return_value=errno.EEXIST):
                with self.assertRaises(NativeBuildError) as raised:
                    rename_noreplace(source, target)
            self.assertEqual(raised.exception.code, "OUTPUT_ALREADY_EXISTS")
            self.assertTrue((source / "owned").exists())
            self.assertTrue(target.is_dir())

    def test_final_view_rejects_wrong_mode_owner_and_symlink(self) -> None:
        expected = {"/usr/local/bin/tool": ("file", 0o555, 0, 0)}
        cases = (
            [{"path": "/usr/local/bin/tool", "kind": "file", "mode": 0o777, "uid": 0, "gid": 0}],
            [{"path": "/usr/local/bin/tool", "kind": "file", "mode": 0o555, "uid": 99, "gid": 0}],
            [{"path": "/usr/local/bin/tool", "kind": "symlink", "mode": 0o555, "uid": 0, "gid": 0}],
        )
        for entries in cases:
            with self.assertRaises(NativeBuildError) as raised:
                validate_final_view(entries, expected)
            self.assertEqual(raised.exception.code, "FINAL_PERMISSION_MISMATCH")

    def test_entrypoint_plan_does_not_create_output(self) -> None:
        with TemporaryDirectory() as directory:
            repository = Path(directory) / "repo"
            repository.mkdir()
            subprocess.run(["git", "-C", str(repository), "init", "--quiet"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.name", "fixture"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.email", "fixture@example.invalid"], check=True)
            (repository / "tracked.txt").write_text("fixture\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "tracked.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "--quiet", "-m", "fixture"], check=True)
            source_commit = subprocess.run(
                ["git", "-C", str(repository), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            output = Path(directory) / "candidate"
            argv = [
                "build-native-candidate.py",
                "--source-commit",
                source_commit,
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
            stdout = StringIO()
            with patch.object(ENTRYPOINT, "REPOSITORY_ROOT", repository), patch.object(sys, "argv", argv), redirect_stdout(stdout):
                result = ENTRYPOINT.main()
            self.assertEqual(result, 0)
            self.assertFalse(output.exists())
            plan = json.loads(stdout.getvalue())
            self.assertTrue(plan["checks"]["source"]["clean"])
            self.assertIn("maven_cache_volume", plan["checks"]["dependencies"])
            self.assertTrue(plan["checks"]["missing_or_invalid"])

    def test_entrypoint_plan_rejects_unknown_source_commit(self) -> None:
        with TemporaryDirectory() as directory:
            repository = Path(directory) / "repo"
            repository.mkdir()
            subprocess.run(["git", "-C", str(repository), "init", "--quiet"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.name", "fixture"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.email", "fixture@example.invalid"], check=True)
            (repository / "tracked.txt").write_text("fixture\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "tracked.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "--quiet", "-m", "fixture"], check=True)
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
            stderr = StringIO()
            with patch.object(ENTRYPOINT, "REPOSITORY_ROOT", repository), patch.object(sys, "argv", argv), redirect_stderr(stderr), redirect_stdout(StringIO()):
                result = ENTRYPOINT.main()
            self.assertEqual(result, 2)
            self.assertIn("ERROR_CODE=SOURCE_COMMIT_NOT_HEAD", stderr.getvalue())
            self.assertFalse(output.exists())

    def test_public_errors_redact_unexpected_detail(self) -> None:
        serialized = serialize_error(ValueError("SENSITIVE_SENTINEL"))
        self.assertNotIn("SENSITIVE_SENTINEL", json.dumps(serialized))

        class ExplodingBuilder:
            def __init__(self, request) -> None:
                del request

            def plan(self):
                raise NativeBuildError("DOCKER_COMMAND_FAILED", "SENSITIVE_SENTINEL")

        argv = [
            "build-native-candidate.py",
            "--source-commit",
            "a" * 40,
            "--image-tag",
            "candidate-1",
            "--output-directory",
            str(Path.cwd() / "native-plan-output"),
            "--api-baseline-image",
            "remote-ops/api:baseline",
            "--gateway-baseline-image",
            "remote-ops/gateway:baseline",
            "--plan",
        ]
        stderr = StringIO()
        with patch.object(ENTRYPOINT, "validate_request", return_value=None), patch.object(ENTRYPOINT, "NativeCandidateBuilder", ExplodingBuilder), patch.object(sys, "argv", argv), redirect_stderr(stderr), redirect_stdout(StringIO()):
            result = ENTRYPOINT.main()
        self.assertEqual(result, 2)
        self.assertIn("ERROR_CODE=DOCKER_COMMAND_FAILED", stderr.getvalue())
        self.assertNotIn("SENSITIVE_SENTINEL", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
