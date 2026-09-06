from __future__ import annotations

import copy
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
from pathlib import Path


REPO = Path(__file__).parents[2]
VALIDATOR = REPO / "deploy" / "p2-003" / "scripts" / "validate-image-provenance.sh"
REWRITER = REPO / "tools" / "rewrite-docker-archive-tag.py"
GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")


def run_command(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        list(arguments),
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"command failed ({result.returncode}): {' '.join(arguments)}\n"
            f"stdout={result.stdout}\nstderr={result.stderr}"
        )
    return result


def docker_inspect(image: str) -> dict[str, object]:
    result = run_command("docker", "image", "inspect", "-f", "{{json .}}", image)
    return json.loads(result.stdout)


def write_json(path: Path, document: object) -> None:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def mutate_archive(source: Path, destination: Path, member_name: str, transform) -> None:
    with tarfile.open(source, "r:") as source_tar, tarfile.open(destination, "w:") as destination_tar:
        for member in source_tar:
            payload = source_tar.extractfile(member) if member.isfile() else None
            if member.name == member_name:
                if payload is None:
                    raise AssertionError(f"cannot mutate non-file archive member: {member_name}")
                document = json.loads(payload.read().decode("utf-8"))
                document = transform(document)
                encoded = json.dumps(document, separators=(",", ":")).encode("utf-8")
                member.size = len(encoded)
                payload = io.BytesIO(encoded)
            destination_tar.addfile(member, payload)


class LoadedImageProvenanceTests(unittest.TestCase):
    """Exercise loaded-mode against real Docker 29 archives and native loads."""

    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("docker") is None:
            raise unittest.SkipTest("Docker CLI is unavailable")
        if not GIT_BASH.is_file():
            raise unittest.SkipTest("Git Bash is required for the Ubuntu validator")
        cls.temp = tempfile.TemporaryDirectory(prefix="remote-ops-loaded-provenance-")
        cls.root = Path(cls.temp.name)
        cls.loaded_tags: list[str] = []

    @classmethod
    def tearDownClass(cls) -> None:
        for image in getattr(cls, "loaded_tags", []):
            run_command("docker", "image", "rm", image, check=False)
        if hasattr(cls, "temp"):
            cls.temp.cleanup()

    def _business_image(self, repository: str) -> tuple[str, dict[str, object]]:
        listing = run_command(
            "docker",
            "image",
            "ls",
            "--no-trunc",
            "--format",
            "{{.Repository}}:{{.Tag}}|{{.ID}}",
        )
        candidates: list[str] = []
        for line in listing.stdout.splitlines():
            reference, image_id = line.split("|", 1)
            if reference.startswith(f"{repository}:") and image_id not in candidates:
                candidates.append(image_id)
        for image_id in candidates:
            inspect = docker_inspect(image_id)
            labels = (inspect.get("Config") or {}).get("Labels") or {}
            revision = str(labels.get("org.opencontainers.image.revision", ""))
            mode = str(labels.get("com.remoteops.build.mode", ""))
            if (
                inspect.get("Architecture") == "amd64"
                and inspect.get("Os") == "linux"
                and len(revision) == 40
                and mode in {"online", "offline-rebase"}
            ):
                return image_id, inspect
        raise unittest.SkipTest(f"no local linux/amd64 business image found for {repository}")

    def _save(self, source: str, name: str) -> Path:
        archive = self.root / name
        run_command("docker", "save", "--output", str(archive), source)
        self.assertTrue(archive.is_file())
        return archive

    def _rewrite(self, archive: Path, tag: str) -> None:
        run_command(sys.executable, str(REWRITER), "--archive", str(archive), "--tag", tag)

    def _manifest_entry(
        self,
        image: str,
        inspect: dict[str, object],
        archive: Path,
        source_commit: str,
        build_mode: str,
        repo_digest: str = "",
    ) -> dict[str, str]:
        return {
            "image": image,
            "image_id": str(inspect["Id"]),
            "platform": "linux/amd64",
            "source_commit": source_commit,
            "repo_digest": repo_digest,
            "build_mode": build_mode,
            "baseline_image_id": "",
            "baseline_original_revision": "",
            "baseline_reference": "",
            "archive": archive.name,
            "sha256": sha256_file(archive),
        }

    def _run_validator(self, manifest: Path, source_commit: str) -> subprocess.CompletedProcess[str]:
        return run_command(
            str(GIT_BASH),
            str(VALIDATOR).replace("\\", "/"),
            "loaded",
            str(manifest).replace("\\", "/"),
            source_commit,
            check=False,
        )

    def _assert_loaded_failure(
        self,
        entries: list[dict[str, str]],
        source_commit: str,
        expected: str,
        name: str,
    ) -> None:
        manifest = self.root / f"negative-{name}.json"
        write_json(manifest, entries)
        result = self._run_validator(manifest, source_commit)
        self.assertNotEqual(result.returncode, 0, name)
        self.assertIn(expected, result.stdout + result.stderr, name)
        print(f"LOADED_NEGATIVE_{name}=PASS")

    def test_real_docker_archive_and_loaded_mode_negative_matrix(self) -> None:
        api_id, api_inspect = self._business_image("remote-ops/api")
        gateway_id, gateway_inspect = self._business_image("remote-ops/gateway")
        source_commit = str(
            (api_inspect.get("Config") or {})
            .get("Labels", {})
            .get("org.opencontainers.image.revision")
        )
        self.assertRegex(source_commit, r"^[0-9a-f]{40}$")
        self.assertEqual(
            source_commit,
            str((gateway_inspect.get("Config") or {}).get("Labels", {}).get("org.opencontainers.image.revision")),
        )

        api_tag_suffix = "fe012-16c-loaded-" + uuid.uuid4().hex
        api_tag = f"remote-ops/api:{api_tag_suffix}"
        gateway_tag = f"remote-ops/gateway:{api_tag_suffix}"
        api_archive = self._save(api_id, "api-linux-amd64.tar")
        gateway_archive = self._save(gateway_id, "gateway-linux-amd64.tar")
        self._rewrite(api_archive, api_tag)
        self._rewrite(gateway_archive, gateway_tag)

        official_specs = (
            ("mysql:8.4", "mysql-8.4-linux-amd64.tar"),
            ("mysql:8.0", "mysql-8.0-linux-amd64.tar"),
            ("guacamole/guacamole:1.6.0", "guacamole-linux-amd64.tar"),
            ("guacamole/guacd:1.6.0", "guacd-linux-amd64.tar"),
        )
        official: list[tuple[str, dict[str, object], Path]] = []
        for image, archive_name in official_specs:
            inspect = docker_inspect(image)
            self.assertEqual(inspect.get("Architecture"), "amd64")
            self.assertEqual(inspect.get("Os"), "linux")
            digests = list(inspect.get("RepoDigests") or [])
            self.assertTrue(digests)
            archive = self._save(image, archive_name)
            official.append((image, inspect, archive))

        # The official images are already present under their frozen tags; only
        # the newly rewritten business archives need a native load in this
        # regression.  The real archive structure for every six entry is still
        # checked by the loaded-mode validator below.
        for image in (api_tag, gateway_tag):
            loaded = run_command("docker", "load", "--input", str(self.root / {
                api_tag: api_archive,
                gateway_tag: gateway_archive,
                **{item[0]: item[2] for item in official},
            }[image]))
            self.assertEqual(loaded.returncode, 0)
            self.loaded_tags.append(image)

        entries = [
            self._manifest_entry(api_tag, api_inspect, api_archive, source_commit, "online"),
            self._manifest_entry(gateway_tag, gateway_inspect, gateway_archive, source_commit, "online"),
        ]
        for image, inspect, archive in official:
            entries.append(
                self._manifest_entry(
                    image,
                    inspect,
                    archive,
                    source_commit,
                    "official",
                    str(list(inspect.get("RepoDigests") or [])[0]),
                )
            )

        positive_manifest = self.root / "positive.json"
        write_json(positive_manifest, entries)
        positive = self._run_validator(positive_manifest, source_commit)
        self.assertEqual(positive.returncode, 0, positive.stdout + positive.stderr)
        self.assertIn("archive metadata: PASS", positive.stdout)
        self.assertIn("CHECK: image-provenance-loaded", positive.stdout)

        wrong_id = copy.deepcopy(entries)
        wrong_id[0]["image_id"] = "sha256:" + "0" * 64
        self._assert_loaded_failure(
            wrong_id,
            source_commit,
            "root descriptor does not match Manifest image ID",
            "wrong-id",
        )

        tampered_archive = self.root / "api-tampered.tar"
        shutil.copyfile(api_archive, tampered_archive)
        with tampered_archive.open("ab") as stream:
            stream.write(b"tampered")
        tampered = copy.deepcopy(entries)
        tampered[0]["archive"] = tampered_archive.name
        self._assert_loaded_failure(
            tampered,
            source_commit,
            "archive SHA-256 differs from Manifest",
            "tampered-archive",
        )

        wrong_revision = copy.deepcopy(entries)
        forged_revision = "f" * 40
        for entry in wrong_revision:
            entry["source_commit"] = forged_revision
        self._assert_loaded_failure(
            wrong_revision,
            forged_revision,
            "config revision does not match Manifest source commit",
            "wrong-revision",
        )

        wrong_architecture = copy.deepcopy(entries)
        wrong_architecture[0]["platform"] = "linux/arm64"
        self._assert_loaded_failure(
            wrong_architecture,
            source_commit,
            "platform mismatch",
            "wrong-architecture",
        )

        old_tag_archive = self.root / "api-old-tag.tar"
        mutate_archive(
            api_archive,
            old_tag_archive,
            "manifest.json",
            lambda document: [{**document[0], "RepoTags": [api_tag, "remote-ops/api:old"]}],
        )
        old_tag = copy.deepcopy(entries)
        old_tag[0]["archive"] = old_tag_archive.name
        old_tag[0]["sha256"] = sha256_file(old_tag_archive)
        self._assert_loaded_failure(
            old_tag,
            source_commit,
            "RepoTags do not contain exactly the final image tag",
            "old-repotag",
        )

        old_ref_archive = self.root / "api-old-ref.tar"

        def add_old_ref(document: dict[str, object]) -> dict[str, object]:
            descriptor = document["manifests"][0]
            annotations = dict(descriptor.get("annotations") or {})
            annotations["com.example.old.ref.name"] = "old"
            descriptor = {**descriptor, "annotations": annotations}
            return {**document, "manifests": [descriptor]}

        mutate_archive(api_archive, old_ref_archive, "index.json", add_old_ref)
        old_ref = copy.deepcopy(entries)
        old_ref[0]["archive"] = old_ref_archive.name
        old_ref[0]["sha256"] = sha256_file(old_ref_archive)
        self._assert_loaded_failure(
            old_ref,
            source_commit,
            "extra OCI image reference",
            "old-oci-ref",
        )


if __name__ == "__main__":
    unittest.main()
