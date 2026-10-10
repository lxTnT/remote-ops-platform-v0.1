import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

BASH_EXECUTABLE = shutil.which("bash") or next(
    (candidate for candidate in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe") if Path(candidate).is_file()),
    None,
)

from runtime_release.layout import LayoutError, resolve_layout


class LayoutResolutionTests(unittest.TestCase):
    def _manifest(self, root: Path, source: str, version: str) -> None:
        files = {
            "VERSION.json": (json.dumps(
                {
                    "schema_version": 2,
                    "product_version": version,
                    "version": version,
                    "layout": "flat-v2",
                    "source_commit": source,
                    "static_materials": [],
                },
                sort_keys=True,
            ) + "\n").encode(),
            "SOURCE-COMMIT.txt": (source + "\n").encode(),
            "scripts/entry.sh": b"#!/usr/bin/env bash\n",
        }
        (root / "scripts").mkdir(parents=True)
        for relative, payload in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        lines = []
        for relative, payload in sorted(files.items()):
            lines.append(f"{hashlib.sha256(payload).hexdigest()}  {relative}")
        (root / "MANIFEST-SHA256.txt").write_bytes(("\n".join(lines) + "\n").encode("ascii"))

    def test_flat_root_and_script_resolve_to_verified_root(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "v2"
            source = "a" * 40
            self._manifest(root, source, "v2.0.0-rc.1")
            layout = resolve_layout(root / "scripts" / "entry.sh", expected_source=source)
            self.assertEqual(layout.kind, "flat-v2")
            self.assertEqual(layout.root, root)
            self.assertEqual(layout.script_root, root / "scripts")
            self.assertEqual(layout.path("scripts/entry.sh"), root / "scripts" / "entry.sh")

    def test_flat_layout_rejects_unlisted_static_file(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "v2"
            source = "b" * 40
            self._manifest(root, source, "v2.0.0-rc.1")
            (root / "scripts" / "unexpected.sh").write_bytes(b"#!/bin/sh\n")
            with self.assertRaisesRegex(LayoutError, "MANIFEST_EXTRA_FILE"):
                resolve_layout(root)

    def test_installed_helper_emits_fixed_layout_identity(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "v2"
            source = "f" * 40
            self._manifest(root, source, "v2.0.0-rc.1")
            helper = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts" / "runtime-layout.py"
            result = subprocess.run(
                [sys.executable, str(helper), str(root), "--expected-source", source],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            document = json.loads(result.stdout)
            self.assertEqual(document["kind"], "flat-v2")
            self.assertEqual(Path(document["root"]), root)
            self.assertEqual(document["source_commit"], source)

    def test_legacy_requires_explicit_opt_in_and_keeps_package_root(self):
        with tempfile.TemporaryDirectory() as name:
            package = Path(name) / "legacy"
            root = package / "deploy" / "p2-003"
            (root / "scripts").mkdir(parents=True)
            (root / "scripts" / "entry.sh").write_bytes(b"#!/bin/sh\n")
            (package / "SOURCE-COMMIT.txt").write_bytes(b"c" * 40 + b"\n")
            with self.assertRaisesRegex(LayoutError, "LEGACY_LAYOUT_NOT_ALLOWED"):
                resolve_layout(root / "scripts" / "entry.sh")
            layout = resolve_layout(root / "scripts" / "entry.sh", allow_legacy=True)
            self.assertEqual(layout.kind, "legacy")
            self.assertEqual(layout.root, package)
            self.assertEqual(layout.runtime_root, root)

    def test_legacy_source_identity_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            parent = Path(name)
            first = parent / "one" / "deploy" / "p2-003"
            (first / "scripts").mkdir(parents=True)
            (first / "scripts" / "entry.sh").write_bytes(b"#!/bin/sh\n")
            (first.parent.parent / "SOURCE-COMMIT.txt").write_bytes(b"d" * 40 + b"\n")
            with self.assertRaisesRegex(LayoutError, "SOURCE_COMMIT_MISMATCH"):
                resolve_layout(first / "scripts" / "entry.sh", allow_legacy=True, expected_source="e" * 40)

    @unittest.skipUnless(BASH_EXECUTABLE, "Bash executable required")
    def test_owned_entrypoint_bash_syntax_on_available_bash(self):
        repository_scripts = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts"
        for name in ("ubuntu-preflight.sh", "ubuntu-deploy.sh", "ubuntu-validate.sh", "fe012-16a-transfer-volume-diagnostic.sh", "fe012-16d-control-path-observer.sh", "fe012-21-contract-preflight.sh", "verify-guacamole-catalog-binding.sh", "p2-003e-precheck.sh", "p2-003e-record-readiness.sh"):
            syntax = subprocess.run([BASH_EXECUTABLE, "-n", str(repository_scripts / name)], check=False, capture_output=True, text=True)
            self.assertEqual(syntax.returncode, 0, f"{name}: {syntax.stderr}")

    @unittest.skipUnless(BASH_EXECUTABLE and os.name == "posix", "Bash/POSIX Linux gate required")
    def test_flat_shell_layout_common_runtime_on_posix(self):
        with tempfile.TemporaryDirectory() as name:
            package = Path(name) / "v2"
            scripts = package / "scripts"
            scripts.mkdir(parents=True)
            repository_scripts = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts"
            for filename in ("runtime-layout.py", "layout_common.sh"):
                (scripts / filename).write_bytes((repository_scripts / filename).read_bytes())
            source = "e" * 40
            (package / "VERSION.json").write_bytes((json.dumps({
                "schema_version": 2,
                "layout": "flat-v2",
                "product_version": "v2.0.0-rc.1",
                "source_commit": source,
            }, sort_keys=True) + "\n").encode())
            (package / "SOURCE-COMMIT.txt").write_bytes((source + "\n").encode())
            manifest_rows = []
            for relative in ("VERSION.json", "SOURCE-COMMIT.txt", "scripts/runtime-layout.py", "scripts/layout_common.sh"):
                payload = (package / relative).read_bytes()
                manifest_rows.append(f"{hashlib.sha256(payload).hexdigest()}  {relative}")
            (package / "MANIFEST-SHA256.txt").write_bytes(("\n".join(manifest_rows) + "\n").encode())
            probe = subprocess.run(
                [BASH_EXECUTABLE, "-c", f"source {scripts / 'layout_common.sh'}; test \"$LAYOUT_RUNTIME_ROOT\" = \"{package}\"; test \"$LAYOUT_SCRIPT_ROOT\" = \"{scripts}\""],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "Bash/POSIX Linux gate required")
    def test_flat_and_explicit_legacy_jar_consumers_execute(self):
        scripts_source = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts"
        source = "a" * 40

        def make_jar(path: Path) -> str:
            path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("META-INF/MANIFEST.MF", f"Manifest-Version: 1.0\nRemoteOps-Source-Commit: {source}\n")
            return hashlib.sha256(path.read_bytes()).hexdigest()

        def run_consumer(package: Path, runtime_root: Path, *, flat: bool) -> None:
            script_root = runtime_root / "scripts"
            script_root.mkdir(parents=True, exist_ok=True)
            for name in ("runtime-layout.py", "validate-extension-jar.sh", "bind-extension-jar.sh"):
                destination = script_root / name
                shutil.copy2(scripts_source / name, destination)
                if name.endswith(".sh"):
                    destination.chmod(0o755)
            extensions = package / "extensions"
            jar = extensions / "remote-ops-guacamole.jar"
            jar_hash = make_jar(jar)
            (extensions / "remote-ops-guacamole.jar.sha256").write_text(
                f"{jar_hash}  remote-ops-guacamole.jar\n", encoding="ascii"
            )
            if flat:
                version = {
                    "schema_version": 2,
                    "layout": "flat-v2",
                    "product_version": "v2.0.0-rc.1",
                    "source_commit": source,
                }
                (package / "VERSION.json").write_text(json.dumps(version, sort_keys=True) + "\n", encoding="utf-8")
                (package / "SOURCE-COMMIT.txt").write_text(source + "\n", encoding="ascii")
                entries = []
                for path in sorted(package.rglob("*")):
                    if path.is_file() and path.name != "MANIFEST-SHA256.txt":
                        entries.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}")
                (package / "MANIFEST-SHA256.txt").write_text("\n".join(entries) + "\n", encoding="ascii")
            else:
                entries = []
                for path in sorted((package / "extensions").rglob("*")):
                    if path.is_file():
                        entries.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}")
                (package / "MANIFEST-SHA256.txt").write_text("\n".join(entries) + "\n", encoding="ascii")
            env_file = runtime_root / ".env"
            configured_jar = "extensions/remote-ops-guacamole.jar" if flat else "../../extensions/remote-ops-guacamole.jar"
            env_file.write_text(
                f"GUACAMOLE_EXTENSION_JAR_HOST_PATH={configured_jar}\n"
                f"GUACAMOLE_EXTENSION_JAR_SHA256={jar_hash}\n",
                encoding="ascii",
            )
            validate = subprocess.run(["bash", str(script_root / "validate-extension-jar.sh")], cwd=runtime_root, check=False, capture_output=True, text=True)
            self.assertEqual(validate.returncode, 0, validate.stderr)
            bind = subprocess.run(["bash", str(script_root / "bind-extension-jar.sh")], cwd=runtime_root, check=False, capture_output=True, text=True)
            self.assertEqual(bind.returncode, 0, bind.stderr)
            self.assertIn(str(jar.resolve()), env_file.read_text(encoding="ascii"))

        with tempfile.TemporaryDirectory() as name:
            base = Path(name)
            flat = base / "flat"
            run_consumer(flat, flat, flat=True)
            legacy = base / "legacy"
            run_consumer(legacy, legacy / "deploy" / "p2-003", flat=False)


if __name__ == "__main__":
    unittest.main()
