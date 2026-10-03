from __future__ import annotations

import hashlib
import importlib.util
import io
import contextlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from native_build.contracts import BuildRequest, NativeBuildError  # noqa: E402
from native_build.docker import DockerAdapter, DockerResult  # noqa: E402
from native_build.pipeline import NativeCandidateBuilder  # noqa: E402
import native_build.pipeline as pipeline  # noqa: E402
from native_build.receipt import ReceiptJournal  # noqa: E402
from native_build.source import freeze_source, verify_frozen_source  # noqa: E402


SOURCE = "a" * 40


class CoreRepairTests(unittest.TestCase):
    def test_cli_plan_data_flow_consumes_external_reference_and_fixed_inputs(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            repository = root / "repo"
            repository.mkdir()
            for args in (
                ("init", "--quiet"),
                ("config", "user.name", "fixture"),
                ("config", "user.email", "fixture@example.invalid"),
            ):
                subprocess.run(["git", "-C", str(repository), *args], check=True, capture_output=True)
            (repository / "tracked.txt").write_text("fixture\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "tracked.txt"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "fixture"], check=True, capture_output=True)
            source_commit = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
            image_id = "sha256:" + "1" * 64
            reference_path = root / "approved-reference.json"
            reference_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "source_commit": source_commit,
                        "platform": "linux/amd64",
                        "approval_id": "cli-plan-fixture",
                        "status": "APPROVED",
                        "baseline_image_ids": {"api": image_id, "gateway": image_id},
                        "reference_image_ids": {"api": image_id, "gateway": image_id, "frontend": image_id},
                        "components": {
                            component: {
                                "/usr/local/bin/tool": {
                                    "kind": "file",
                                    "mode": 0o555,
                                    "uid": 0,
                                    "gid": 0,
                                    "sha256": "b" * 64,
                                }
                            }
                            for component in ("api", "gateway", "frontend")
                        },
                        "source_evidence_sha256": "c" * 64,
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            reference_sha = hashlib.sha256(reference_path.read_bytes()).hexdigest()

            def runner(arguments, **kwargs):
                del kwargs
                command = tuple(arguments[1:])
                if command and command[0] == "version":
                    return DockerResult(stdout="29.7.2\n")
                if command[:2] == ("volume", "inspect"):
                    return DockerResult(stdout="[{}]\n")
                if command[:2] == ("image", "inspect"):
                    reference = str(command[-1])
                    if reference.startswith("remote-ops/") and reference not in {
                        "remote-ops/api:baseline",
                        "remote-ops/gateway:baseline",
                    }:
                        return DockerResult(stderr="Error: No such image\n", returncode=1)
                    if reference in {"remote-ops/api:baseline", "remote-ops/gateway:baseline"}:
                        inspect = {
                            "Id": image_id,
                            "Architecture": "amd64",
                            "Os": "linux",
                            "Config": {"Labels": {"org.opencontainers.image.revision": source_commit}},
                        }
                    elif reference == pipeline.MAVEN_DIGEST_REFERENCE:
                        inspect = {
                            "Id": image_id,
                            "Architecture": "amd64",
                            "Os": "linux",
                            "RepoDigests": [pipeline.MAVEN_DIGEST_REFERENCE],
                        }
                    else:
                        inspect = {
                            "Id": image_id,
                            "Architecture": "amd64",
                            "Os": "linux",
                            "RepoDigests": [f"docker.io/{reference}@sha256:" + "d" * 64],
                        }
                    return DockerResult(stdout=json.dumps([inspect]))
                return DockerResult()

            entrypoint_path = TOOLS / "build-native-candidate.py"
            spec = importlib.util.spec_from_file_location("core_repair_entrypoint", entrypoint_path)
            if spec is None or spec.loader is None:
                raise AssertionError("unable to load native entrypoint")
            entrypoint = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(entrypoint)
            output = io.StringIO()
            argv = [
                "--source-commit",
                source_commit,
                "--image-tag",
                "cli-plan",
                "--output-directory",
                str(root / "candidate"),
                "--api-baseline-image",
                "remote-ops/api:baseline",
                "--gateway-baseline-image",
                "remote-ops/gateway:baseline",
                "--legacy-reference",
                str(reference_path),
                "--legacy-reference-sha256",
                reference_sha,
                "--plan",
            ]
            with patch.object(entrypoint, "REPOSITORY_ROOT", repository), patch.object(pipeline, "DockerAdapter", lambda: DockerAdapter(binary="docker", runner=runner)), patch.object(pipeline.shutil, "which", side_effect=lambda name: "docker" if name == "docker" else None), contextlib.redirect_stdout(output):
                self.assertEqual(entrypoint.main(argv), 0)
            plan = json.loads(output.getvalue())
            self.assertEqual(plan["status"], "PLAN")
            self.assertEqual(plan["checks"]["legacy_reference"]["actual_sha256"], reference_sha)
            self.assertTrue(plan["checks"]["maven_cache"]["present"])
            self.assertIn("input_digest", plan["checks"])

    def test_external_reference_is_hash_bound_and_source_external(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference_path = root / "approved-reference.json"
            image_id = "sha256:" + "1" * 64
            component = {
                "/usr/local/bin/remote-ops": {
                    "kind": "file",
                    "mode": 0o555,
                    "uid": 0,
                    "gid": 0,
                    "sha256": "b" * 64,
                }
            }
            reference_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "source_commit": SOURCE,
                        "platform": "linux/amd64",
                        "approval_id": "approval-fixture",
                        "status": "APPROVED",
                        "baseline_image_ids": {"api": image_id, "gateway": image_id},
                        "reference_image_ids": {"api": image_id, "gateway": image_id, "frontend": image_id},
                        "components": {"api": component, "gateway": component, "frontend": component},
                        "source_evidence_sha256": "c" * 64,
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            request = BuildRequest(
                SOURCE,
                "candidate",
                root / "output",
                "api:baseline",
                "gateway:baseline",
                root,
                legacy_reference=reference_path,
                legacy_reference_sha256=hashlib.sha256(reference_path.read_bytes()).hexdigest(),
            )
            builder = NativeCandidateBuilder(request, docker=object())
            loaded = builder._load_reference()
            self.assertEqual(loaded.path, reference_path)
            self.assertEqual(loaded.source_commit, SOURCE)
            self.assertEqual(loaded.reference_image_ids["frontend"], image_id)
            with self.assertRaises(NativeBuildError) as raised:
                NativeCandidateBuilder(
                    BuildRequest(
                        SOURCE,
                        "candidate",
                        root / "other",
                        "api:baseline",
                        "gateway:baseline",
                        root,
                        legacy_reference=reference_path,
                        legacy_reference_sha256="d" * 64,
                    ),
                    docker=object(),
                )._load_reference()
            self.assertEqual(raised.exception.code, "LEGACY_REFERENCE_HASH_MISMATCH")

    def test_generated_build_outputs_do_not_change_frozen_source(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            repository = root / "repo"
            repository.mkdir()
            import subprocess

            for args in (("init", "--quiet"), ("config", "user.name", "fixture"), ("config", "user.email", "fixture@example.invalid")):
                subprocess.run(["git", "-C", str(repository), *args], check=True, capture_output=True)
            (repository / "tracked.txt").write_text("source\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "tracked.txt"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "fixture"], check=True, capture_output=True)
            commit = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
            run_root = root / "run"
            run_root.mkdir()
            frozen = freeze_source(repository, commit, run_root, "1" * 32)
            output = frozen.context / "gateway" / "guacamole-extension" / "production" / "target"
            output.mkdir(parents=True)
            (output / "generated.jar").write_bytes(b"generated")
            verify_frozen_source(
                root=frozen.root,
                context=frozen.context,
                archive=frozen.archive,
                run_root=run_root,
                run_id="1" * 32,
                source_commit=commit,
                source_digest=frozen.source_digest,
                archive_digest=frozen.archive_digest,
            )

    def test_unknown_phase_is_monotonic_and_records_elapsed(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.json"
            journal = ReceiptJournal(path, run_id="2" * 32, source_commit=SOURCE)
            journal.record_phase("JAR", "RUNNING")
            journal.record_phase("JAR", "UNKNOWN", primary_failure={"code": "DOCKER_JSON_INVALID"}, exit=-1)
            journal.record_phase("JAR", "FAILED", primary_failure={"code": "JAR_BUILD_FAILED"})
            row = journal.data["phase_results"]["JAR"]
            self.assertEqual(row["state"], "UNKNOWN")
            self.assertIn("start", row)
            self.assertIn("end", row)
            self.assertIn("elapsed", row)
            self.assertEqual(journal.status, "UNKNOWN")

    def test_jar_stage_is_relative_and_hash_bound(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            run_root = root / (".candidate.native-run-" + "3" * 32)
            run_root.mkdir()
            request = BuildRequest(SOURCE, "candidate", root / "candidate", "api:baseline", "gateway:baseline", root)
            builder = NativeCandidateBuilder(request, docker=object())
            builder.run_id = "3" * 32
            builder.run_root = run_root
            builder.journal = ReceiptJournal(run_root / "journal.json", run_id=builder.run_id, source_commit=SOURCE)
            source = run_root / "attempts" / "jar-1" / "gateway" / "guacamole-extension" / "production" / "target"
            source.mkdir(parents=True)
            jar = source / "remote-ops-guacamole-extension-0.1.0.jar"
            jar.write_bytes(b"valid fixture jar")
            row = {"kind": "jar", "path": str(jar), "sha256": hashlib.sha256(jar.read_bytes()).hexdigest()}
            builder.journal.record_artifact(**row)
            stage = root / (".candidate.native-stage-" + "3" * 32)
            stage.mkdir()
            result = builder._stage_jar(row, stage)
            self.assertEqual(result["path"], "jar/remote-ops-guacamole-extension-0.1.0.jar")
            self.assertTrue((stage / result["path"]).is_file())
            self.assertFalse(str(run_root) in json.dumps(result))


if __name__ == "__main__":
    unittest.main()
