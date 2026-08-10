from __future__ import annotations

import importlib.util
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "rewrite-docker-archive-tag.py"
SPEC = importlib.util.spec_from_file_location("rewrite_docker_archive_tag", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class RewriteDockerArchiveTagTests(unittest.TestCase):
    def _archive(self, repo_tags: object = None) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "image.tar"
        manifest = json.dumps([{"Config": "config.json", "RepoTags": repo_tags, "Layers": []}]).encode()
        with tarfile.open(path, "w:") as archive:
            info = tarfile.TarInfo("manifest.json")
            info.size = len(manifest)
            archive.addfile(info, io.BytesIO(manifest))
        return path

    def test_rewrites_untagged_archive_to_exact_business_tag(self) -> None:
        archive = self._archive()
        MODULE.rewrite(archive, "remote-ops/api:release-1")
        with tarfile.open(archive, "r:") as document:
            payload = json.load(document.extractfile("manifest.json"))
        self.assertEqual(payload[0]["RepoTags"], ["remote-ops/api:release-1"])

    def test_rewrites_frontend_archive_to_exact_business_tag(self) -> None:
        archive = self._archive()
        MODULE.rewrite(archive, "remote-ops/frontend:fe004-final-c376419")
        with tarfile.open(archive, "r:") as document:
            payload = json.load(document.extractfile("manifest.json"))
        self.assertEqual(payload[0]["RepoTags"], ["remote-ops/frontend:fe004-final-c376419"])

    def test_rejects_archive_that_already_has_a_tag(self) -> None:
        archive = self._archive(["remote-ops/api:old"])
        with self.assertRaisesRegex(RuntimeError, "already contains a tag"):
            MODULE.rewrite(archive, "remote-ops/api:new")

    def test_rejects_uncontrolled_target_tag(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "outside"):
            MODULE.rewrite(self._archive(), "example.invalid/api:new")

    def test_rejects_uncontrolled_remote_ops_component_tag(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "outside"):
            MODULE.rewrite(self._archive(), "remote-ops/worker:new")


if __name__ == "__main__":
    unittest.main()
