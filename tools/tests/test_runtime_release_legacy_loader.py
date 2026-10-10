"""Bounded tests for the explicit legacy module loader/material closure."""

from __future__ import annotations

import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.material import (  # noqa: E402
    _FIXED_SOURCE_FILES,
    _FIXED_STATIC_MATERIALS,
)


ROOT = Path(__file__).parents[2]
THIN_ENTRY = ROOT / "deploy" / "p2-003" / "scripts" / "remoteops"
PACKAGE_VALIDATOR = ROOT / "tools" / "validate-delivery-package.ps1"
MODULE_NAMES = (
    "__init__",
    "core",
    "layout",
    "material",
    "config",
    "locks",
    "owner",
    "operations",
    "application",
    "legacy",
    "cli",
)


class LegacyLoaderClosureTests(unittest.TestCase):
    def test_legacy_is_in_every_exact_static_closure(self) -> None:
        self.assertIn("tools/runtime_release/legacy.py", _FIXED_SOURCE_FILES)
        self.assertIn("scripts/runtime_release/legacy.py", _FIXED_STATIC_MATERIALS)

        thin = THIN_ENTRY.read_text(encoding="utf-8")
        self.assertIn("'legacy'", thin)

        validator = PACKAGE_VALIDATOR.read_text(encoding="utf-8")
        self.assertIn("'scripts/runtime_release/legacy.py'", validator)

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash"),
        "the thin root-owned loader gate runs in the isolated Linux environment",
    )
    def test_thin_entry_executes_registered_legacy_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._make_package(Path(temporary))
            result = self._run(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "source")

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash"),
        "the thin root-owned loader gate runs in the isolated Linux environment",
    )
    def test_thin_entry_rejects_missing_legacy_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._make_package(Path(temporary))
            (root / "scripts" / "runtime_release" / "legacy.py").unlink()
            self._remove_manifest_entry(root, "scripts/runtime_release/legacy.py")

            result = self._run(root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("BOOTSTRAP_INPUT_INVALID", result.stderr)

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash"),
        "the thin root-owned loader gate runs in the isolated Linux environment",
    )
    def test_thin_entry_rejects_corrupt_legacy_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._make_package(Path(temporary))
            legacy = root / "scripts" / "runtime_release" / "legacy.py"
            legacy.write_text('VALUE = "tampered"\n', encoding="utf-8")
            legacy.chmod(0o644)

            result = self._run(root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("BOOTSTRAP_INPUT_INVALID", result.stderr)

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash"),
        "the thin root-owned loader gate runs in the isolated Linux environment",
    )
    def test_thin_entry_rejects_unregistered_runtime_module(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._make_package(
                Path(temporary),
                cli_source=(
                    "from runtime_release.legacy import VALUE\n"
                    "import runtime_release.unregistered\n"
                    "def main():\n"
                    "    print(VALUE)\n"
                    "    return 0\n"
                ),
            )

            result = self._run(root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unregistered runtime dependency", result.stderr)

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash"),
        "the thin root-owned loader gate runs in the isolated Linux environment",
    )
    def test_thin_entry_does_not_execute_legacy_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = self._make_package(Path(temporary))
            legacy = root / "scripts" / "runtime_release" / "legacy.py"
            marker = Path(temporary) / "cache-executed"
            safe_prefix = 'VALUE = "source"\n'
            malicious_prefix = (
                f"open({str(marker)!r}, 'w').write('cache')\n"
                'VALUE = "source"\n'
            )
            width = max(len(safe_prefix), len(malicious_prefix))
            safe = safe_prefix + ("#" * (width - len(safe_prefix))) + "\n"
            malicious = malicious_prefix + ("#" * (width - len(malicious_prefix))) + "\n"
            self.assertEqual(len(safe), len(malicious))
            legacy.write_text(malicious, encoding="utf-8")
            legacy.chmod(0o644)
            pycache = legacy.parent / "__pycache__"
            pycache.mkdir()
            cached = pycache / (
                f"legacy.cpython-{sys.version_info.major}{sys.version_info.minor}.pyc"
            )
            py_compile.compile(str(legacy), cfile=str(cached), doraise=True)
            stat_result = legacy.stat()
            legacy.write_text(safe, encoding="utf-8")
            legacy.chmod(0o644)
            os.utime(legacy, ns=(stat_result.st_atime_ns, stat_result.st_mtime_ns))
            manifest = root / "MANIFEST-SHA256.txt"
            rows = []
            for line in manifest.read_text(encoding="utf-8").splitlines(True):
                if line.endswith("  scripts/runtime_release/legacy.py\n"):
                    line = (
                        f"{hashlib.sha256(safe.encode('utf-8')).hexdigest()}  "
                        "scripts/runtime_release/legacy.py\n"
                    )
                rows.append(line)
            manifest.write_text("".join(rows), encoding="utf-8")

            result = self._run(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "source")
            self.assertFalse(marker.exists())

    def _make_package(self, temporary: Path, *, cli_source: str | None = None) -> Path:
        root = temporary / "package"
        package = root / "scripts" / "runtime_release"
        package.mkdir(parents=True)
        (root / "VERSION.json").write_text(
            json.dumps({"schema_version": 2, "layout": "flat-v2"}) + "\n",
            encoding="utf-8",
        )
        (root / "scripts" / "runtime-layout.py").write_text("# helper\n", encoding="utf-8")
        (root / "scripts" / "layout_common.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        sources = {name: "# module\n" for name in MODULE_NAMES}
        sources["legacy"] = 'VALUE = "source"\n'
        sources["cli"] = cli_source or (
            "from runtime_release.legacy import VALUE\n"
            "def main():\n"
            "    print(VALUE)\n"
            "    return 0\n"
        )
        for name, payload in sources.items():
            (package / f"{name}.py").write_text(payload, encoding="utf-8")
        manifest_names = [
            "scripts/remoteops",
            "scripts/runtime-layout.py",
            "scripts/layout_common.sh",
            *(f"scripts/runtime_release/{name}.py" for name in MODULE_NAMES),
        ]
        script = root / "scripts" / "remoteops"
        script.write_bytes(THIN_ENTRY.read_bytes())
        script.chmod(0o755)
        rows = []
        for name in manifest_names:
            payload = (root / name).read_bytes()
            rows.append(f"{hashlib.sha256(payload).hexdigest()}  {name}\n")
        (root / "MANIFEST-SHA256.txt").write_text("".join(rows), encoding="utf-8")
        for path in (root, root / "scripts", package):
            path.chmod(0o755)
        for path in root.rglob("*"):
            if path.is_file() and path != script:
                path.chmod(0o644)
        return root

    def _remove_manifest_entry(self, root: Path, relative: str) -> None:
        manifest = root / "MANIFEST-SHA256.txt"
        rows = [
            line
            for line in manifest.read_text(encoding="utf-8").splitlines(True)
            if not line.endswith(f"  {relative}\n")
        ]
        manifest.write_text("".join(rows), encoding="utf-8")

    def _run(self, root: Path) -> subprocess.CompletedProcess[str]:
        environment = {
            "HOME": str(root / "empty-home"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        (root / "empty-home").mkdir()
        return subprocess.run(
            ["bash", str(root / "scripts" / "remoteops"), "--help"],
            cwd=root,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )


if __name__ == "__main__":
    unittest.main()
