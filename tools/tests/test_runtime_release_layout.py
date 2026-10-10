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

from runtime_release.layout import LayoutError, resolve_layout  # noqa: E402


class LayoutResolutionTests(unittest.TestCase):
    def _copy_runtime_package(self, scripts: Path) -> None:
        source = Path(__file__).parents[2] / "tools" / "runtime_release"
        destination = scripts / "runtime_release"
        destination.mkdir(parents=True, exist_ok=True)
        for path in sorted(source.glob("*.py")):
            shutil.copy2(path, destination / path.name)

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

    def test_installed_helper_does_not_import_adjacent_tools_module(self):
        with tempfile.TemporaryDirectory() as name:
            checkout = Path(name) / "checkout"
            root = checkout / "release" / "v2"
            scripts = root / "scripts"
            scripts.mkdir(parents=True)
            source = "1" * 40
            helper_source = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts" / "runtime-layout.py"
            helper = scripts / "runtime-layout.py"
            helper.write_bytes(helper_source.read_bytes())
            version = (json.dumps({
                "schema_version": 2,
                "product_version": "v2.0.0-rc.1",
                "layout": "flat-v2",
                "source_commit": source,
            }, sort_keys=True) + "\n").encode()
            source_bytes = (source + "\n").encode("ascii")
            (root / "VERSION.json").write_bytes(version)
            (root / "SOURCE-COMMIT.txt").write_bytes(source_bytes)
            rows = {
                "VERSION.json": version,
                "SOURCE-COMMIT.txt": source_bytes,
                "scripts/runtime-layout.py": helper.read_bytes(),
            }
            (root / "MANIFEST-SHA256.txt").write_bytes(
                "".join(
                    f"{hashlib.sha256(payload).hexdigest()}  {relative}\n"
                    for relative, payload in sorted(rows.items())
                ).encode("ascii")
            )
            malicious = checkout / "tools" / "runtime_release"
            malicious.mkdir(parents=True)
            (malicious / "__init__.py").write_text("\n", encoding="ascii")
            marker = Path(name) / "imported.marker"
            (malicious / "layout.py").write_text(
                "import os\nfrom pathlib import Path\n"
                "Path(os.environ['LAYOUT_IMPORT_MARKER']).write_text('imported')\n"
                "raise RuntimeError('malicious adjacent module imported')\n",
                encoding="ascii",
            )
            environment = os.environ.copy()
            environment["LAYOUT_IMPORT_MARKER"] = str(marker)
            result = subprocess.run(
                [sys.executable, str(helper), str(root), "--expected-source", source],
                cwd=checkout,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["kind"], "flat-v2")
            self.assertFalse(marker.exists(), result.stderr)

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
                destination = scripts / filename
                destination.write_bytes((repository_scripts / filename).read_bytes())
                if filename == "runtime-layout.py":
                    destination.chmod(0o755)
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
    def test_layout_common_env_codec_decodes_quotes_and_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as name:
            package = Path(name) / "v2"
            scripts = package / "scripts"
            scripts.mkdir(parents=True)
            repository_scripts = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts"
            for filename in ("runtime-layout.py", "layout_common.sh"):
                destination = scripts / filename
                destination.write_bytes((repository_scripts / filename).read_bytes())
                destination.chmod(0o755 if filename == "runtime-layout.py" else 0o644)
            self._copy_runtime_package(scripts)
            source = "e" * 40
            version = (json.dumps({
                "schema_version": 2,
                "layout": "flat-v2",
                "product_version": "v2.0.0-rc.1",
                "source_commit": source,
            }, sort_keys=True) + "\n").encode()
            (package / "VERSION.json").write_bytes(version)
            (package / "SOURCE-COMMIT.txt").write_bytes((source + "\n").encode())
            env = package / ".env"
            env.write_bytes(
                b"COMPOSE_PROJECT_NAME='quoted # project'\n"
                b"APP_LOG_LEVEL=\"dollar $ and \\\"quote\\\"\"\n"
            )
            rows = []
            for path in sorted(package.rglob("*")):
                if path.is_file() and path.name not in {"MANIFEST-SHA256.txt", ".env"}:
                    rows.append(
                        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}"
                    )
            (package / "MANIFEST-SHA256.txt").write_bytes(("\n".join(rows) + "\n").encode("ascii"))
            probe = subprocess.run(
                [
                    BASH_EXECUTABLE,
                    "-c",
                    f"source '{scripts / 'layout_common.sh'}'; printf '<%s>|<%s>' \"$(layout_env_value COMPOSE_PROJECT_NAME)\" \"$(layout_env_value APP_LOG_LEVEL)\"",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertEqual(probe.stdout, '<quoted # project>|<dollar $ and "quote">')
            env.write_bytes(env.read_bytes() + b"APP_LOG_LEVEL=duplicate\n")
            duplicate = subprocess.run(
                [BASH_EXECUTABLE, "-c", f"source '{scripts / 'layout_common.sh'}'; layout_env_value APP_LOG_LEVEL"],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(duplicate.returncode, 0)

    def test_browser_origin_validator_uses_shared_codec_and_rejects_invalid_values(self):
        from runtime_release.config import render_env

        validator = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts" / "validate-browser-origin.py"

        def run(values: dict[str, str]) -> subprocess.CompletedProcess[str]:
            env_path = Path(tempfile.mkdtemp()) / ".env"
            env_path.write_text(render_env(values, schema=None), encoding="utf-8", newline="\n")
            return subprocess.run(
                [sys.executable, str(validator), str(env_path)],
                check=False,
                capture_output=True,
                text=True,
            )

        valid = {
            "BROWSER_TRANSPORT_MODE": "http",
            "BROWSER_NGINX_TEMPLATE": "remote-ops-p2-003-http.conf.template",
            "BROWSER_NGINX_CONFIG_FILE": "/etc/nginx/remote-ops.conf",
            "APP_CORS_ORIGINS": '["http://quoted-$-origin.test"]',
            "GATEWAY_BROWSER_ALLOWED_ORIGINS": '["http://quoted-$-origin.test"]',
            "GATEWAY_GUACAMOLE_BROWSER_ORIGIN": "http://quoted-$-origin.test",
        }
        self.assertEqual(run(valid).returncode, 0)
        invalid_scheme = dict(valid)
        invalid_scheme["APP_CORS_ORIGINS"] = '["https://quoted-$-origin.test"]'
        self.assertNotEqual(run(invalid_scheme).returncode, 0)
        invalid_json = dict(valid)
        invalid_json["APP_CORS_ORIGINS"] = "not-json"
        self.assertNotEqual(run(invalid_json).returncode, 0)
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / ".env"
            legacy.write_text(
                "BROWSER_TRANSPORT_MODE=http\n"
                "BROWSER_NGINX_TEMPLATE=remote-ops-p2-003-http.conf.template\n"
                "BROWSER_NGINX_CONFIG_FILE=/etc/nginx/remote-ops.conf\n"
                "APP_CORS_ORIGINS=[\"http://legacy-origin.test\"]\n"
                "GATEWAY_BROWSER_ALLOWED_ORIGINS=[\"http://legacy-origin.test\"]\n"
                "GATEWAY_GUACAMOLE_BROWSER_ORIGIN=http://legacy-origin.test\n",
                encoding="utf-8",
                newline="\n",
            )
            legacy_result = subprocess.run(
                [sys.executable, str(validator), str(legacy)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(legacy_result.returncode, 0, legacy_result.stderr)

    def test_browser_validator_codec_closure_rejects_corruption_and_ignores_cache_neighbors(self):
        with tempfile.TemporaryDirectory() as name:
            checkout = Path(name) / "checkout"
            package = checkout / "release" / "v2"
            scripts = package / "scripts"
            scripts.mkdir(parents=True)
            validator_source = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts" / "validate-browser-origin.py"
            validator = scripts / "validate-browser-origin.py"
            validator.write_bytes(validator_source.read_bytes())
            runtime_source = Path(__file__).parents[2] / "tools" / "runtime_release"
            runtime_package = scripts / "runtime_release"
            runtime_package.mkdir()
            for name_part in ("__init__.py", "core.py", "config.py"):
                shutil.copy2(runtime_source / name_part, runtime_package / name_part)
            for path in (validator, runtime_package / "__init__.py", runtime_package / "core.py", runtime_package / "config.py"):
                path.chmod(0o755 if path == validator else 0o644)
            rows = {}
            for path in (validator, runtime_package / "__init__.py", runtime_package / "core.py", runtime_package / "config.py"):
                rows[path.relative_to(package).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
            (package / "MANIFEST-SHA256.txt").write_bytes(
                "".join(f"{digest}  {relative}\n" for relative, digest in sorted(rows.items())).encode("ascii")
            )
            env = package / ".env"
            env.write_text(
                "BROWSER_TRANSPORT_MODE=http\n"
                "BROWSER_NGINX_TEMPLATE=remote-ops-p2-003-http.conf.template\n"
                "BROWSER_NGINX_CONFIG_FILE=/etc/nginx/remote-ops.conf\n"
                "APP_CORS_ORIGINS=[\"http://neighbor.test\"]\n"
                "GATEWAY_BROWSER_ALLOWED_ORIGINS=[\"http://neighbor.test\"]\n"
                "GATEWAY_GUACAMOLE_BROWSER_ORIGIN=http://neighbor.test\n",
                encoding="utf-8",
                newline="\n",
            )
            adjacent = checkout / "tools" / "runtime_release"
            adjacent.mkdir(parents=True)
            marker = Path(name) / "adjacent-imported.marker"
            (adjacent / "__init__.py").write_text("\n", encoding="ascii")
            (adjacent / "config.py").write_text(
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('imported')\n"
                "raise RuntimeError('adjacent module imported')\n",
                encoding="ascii",
            )
            cache = runtime_package / "__pycache__"
            cache.mkdir()
            (cache / "config.cpython-314.pyc").write_bytes(b"malicious cache payload")

            def run_validator() -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, str(validator), str(env)],
                    cwd=checkout,
                    check=False,
                    capture_output=True,
                    text=True,
                )

            valid = run_validator()
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertFalse(marker.exists())
            original_config = (runtime_package / "config.py").read_bytes()
            (runtime_package / "config.py").write_bytes(b"raise RuntimeError('corrupt')\n")
            corrupt = run_validator()
            self.assertNotEqual(corrupt.returncode, 0)
            self.assertFalse(marker.exists())
            (runtime_package / "config.py").write_bytes(original_config)
            (runtime_package / "core.py").unlink()
            missing = run_validator()
            self.assertNotEqual(missing.returncode, 0)
            self.assertFalse(marker.exists())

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
            for name in ("runtime-layout.py", "layout_common.sh", "validate-extension-jar.sh", "bind-extension-jar.sh"):
                destination = script_root / name
                shutil.copy2(scripts_source / name, destination)
                if name.endswith(".sh") or name == "runtime-layout.py":
                    destination.chmod(0o755)
            self._copy_runtime_package(script_root)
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
                for path in sorted(package.rglob("*")):
                    if path.is_file() and path.name not in {"MANIFEST-SHA256.txt", ".env", "docker-compose.yml"}:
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

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "Bash/POSIX Linux gate required")
    def test_ubuntu_preflight_flat_and_legacy_real_root_probe_with_fake_child(self):
        scripts_source = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts"

        def run_h(package: Path, runtime_root: Path, *, flat: bool) -> Path:
            scripts = runtime_root / "scripts"
            scripts.mkdir(parents=True, exist_ok=True)
            for name in ("runtime-layout.py", "layout_common.sh", "ubuntu-preflight.sh"):
                destination = scripts / name
                shutil.copy2(scripts_source / name, destination)
                destination.chmod(0o755)
            self._copy_runtime_package(scripts)
            log = package / "h-root.log"
            fake_child = scripts / "fe012-21-contract-preflight.sh"
            fake_child.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$PWD\" > \"$H_PROBE_LOG\"\nexit 0\n", encoding="utf-8")
            fake_child.chmod(0o755)
            validator = scripts / "validate-image-provenance.sh"
            validator.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="ascii")
            validator.chmod(0o755)
            (runtime_root / ".env").write_text("SYNTHETIC=1\n", encoding="ascii")
            (runtime_root / "docker-compose.yml").write_text("services: {}\n", encoding="ascii")
            source = "b" * 40
            (runtime_root / "provenance.txt").write_text("source_commit=" + source + "\n", encoding="ascii")
            (runtime_root / "Dockerfile.app").write_text('ENTRYPOINT ["/usr/local/bin/remote-ops-app-entrypoint"]\n', encoding="ascii")
            (runtime_root / "Dockerfile.gateway").write_text('ENTRYPOINT ["/usr/local/bin/remote-ops-gateway-entrypoint"]\n', encoding="ascii")
            (scripts / "app-entrypoint.sh").write_text("#!/usr/bin/env bash\nfe012-21-contract-preflight\n", encoding="ascii")
            (scripts / "gateway-entrypoint.sh").write_text("#!/usr/bin/env bash\nfe012-21-contract-preflight\n", encoding="ascii")
            offline = runtime_root / "offline-images"
            offline.mkdir(parents=True)
            (offline / "MANIFEST.json").write_text("[]\n", encoding="ascii")
            (offline / "SOURCE-COMMIT.txt").write_text(source + "\n", encoding="ascii")
            (runtime_root / ".env").write_text(
                "SYNTHETIC=1\n"
                "FE012_21_IMAGE_REVISION=" + source + "\n"
                "FE012_21_PACKAGE_PROVENANCE_FILE=provenance.txt\n"
                "FE012_21_HOST_BACKEND_DATABASE_URL=mysql://synthetic\n"
                "FE012_21_HOST_GATEWAY_DATABASE_URL=mysql://synthetic\n"
                "FE012_21_EVENT_CAPABILITIES=v1,receipt,manual_hold\n",
                encoding="ascii",
            )
            if flat:
                (package / "VERSION.json").write_text(json.dumps({
                    "schema_version": 2,
                    "layout": "flat-v2",
                    "product_version": "v2.0.0-rc.1",
                    "source_commit": source,
                }, sort_keys=True) + "\n", encoding="utf-8")
                (package / "SOURCE-COMMIT.txt").write_text(source + "\n", encoding="ascii")
                rows = []
                for path in sorted(package.rglob("*")):
                    if path.is_file() and path.name != "MANIFEST-SHA256.txt" and path.name != ".env":
                        rows.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}")
                (package / "MANIFEST-SHA256.txt").write_text("\n".join(rows) + "\n", encoding="ascii")
            else:
                rows = []
                for path in sorted(package.rglob("*")):
                    if path.is_file() and path.name not in {"MANIFEST-SHA256.txt", ".env", "docker-compose.yml"}:
                        rows.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}")
                (package / "MANIFEST-SHA256.txt").write_text("\n".join(rows) + "\n", encoding="ascii")
            fake_bin = package.parent / f"{package.name}-fake-bin"
            fake_bin.mkdir()
            for command in ("docker", "openssl", "curl", "ss", "nginx"):
                tool = fake_bin / command
                tool.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="ascii")
                tool.chmod(0o755)
            environment = os.environ.copy()
            environment["PATH"] = f"{fake_bin}:{environment.get('PATH', '')}"
            environment["H_PROBE_LOG"] = str(log)
            result = subprocess.run(["bash", str(scripts / "ubuntu-preflight.sh")], cwd=runtime_root, env=environment, check=False, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(log.is_file(), result.stderr)
            self.assertEqual(log.read_text(encoding="utf-8").splitlines(), [str(runtime_root)])
            return log

        with tempfile.TemporaryDirectory() as name:
            base = Path(name)
            run_h(base / "flat", base / "flat", flat=True)
            run_h(base / "legacy", base / "legacy" / "deploy" / "p2-003", flat=False)

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "Bash/POSIX Linux gate required")
    def test_fe01221_contract_preflight_flat_and_legacy_material_paths(self):
        scripts_source = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts"
        source = "c" * 40
        commands = {
            "app-migrate": ["api", ["alembic", "upgrade", "head"]],
            "api": ["api", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]],
            "revoke-worker": ["api", ["remote-ops-guacamole-revoke-worker"]],
            "sync-worker": ["api", ["python", "-m", "app.tasks.feishu_sync_scheduler"]],
            "proxmox-refresh-worker": ["api", ["python", "-m", "app.tasks.proxmox_refresh_scheduler"]],
            "gateway-migrate": ["gateway", ["alembic", "upgrade", "head"]],
            "gateway": ["gateway", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]],
            "gateway-worker": ["gateway", ["python", "-m", "app.worker"]],
        }

        def run_contract(
            package: Path,
            runtime_root: Path,
            *,
            flat: bool,
            corrupt_helper: bool = False,
            corrupt_common: bool = False,
        ) -> subprocess.CompletedProcess[str]:
            scripts = runtime_root / "scripts"
            scripts.mkdir(parents=True, exist_ok=True)
            for name in ("runtime-layout.py", "layout_common.sh", "fe012-21-contract-preflight.sh"):
                destination = scripts / name
                shutil.copy2(scripts_source / name, destination)
                destination.chmod(0o755)
            self._copy_runtime_package(scripts)
            validator_log = package.parent / (package.name + "-validator.log")
            (scripts / "validate-image-provenance.sh").write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$PWD\" > \"$FAKE_VALIDATOR_LOG\"\nexit 0\n", encoding="ascii")
            (scripts / "validate-image-provenance.sh").chmod(0o755)
            (scripts / "app-entrypoint.sh").write_text("#!/usr/bin/env bash\nfe012-21-contract-preflight\n", encoding="ascii")
            (scripts / "gateway-entrypoint.sh").write_text("#!/usr/bin/env bash\nfe012-21-contract-preflight\n", encoding="ascii")
            (runtime_root / "Dockerfile.app").write_text('ENTRYPOINT ["/usr/local/bin/remote-ops-app-entrypoint"]\n', encoding="ascii")
            (runtime_root / "Dockerfile.gateway").write_text('ENTRYPOINT ["/usr/local/bin/remote-ops-gateway-entrypoint"]\n', encoding="ascii")
            image_dir = runtime_root / "offline-images"
            image_dir.mkdir(parents=True, exist_ok=True)
            manifest = [
                {"image": "remote-ops/api:" + source, "source_commit": source, "image_id": "sha256:" + "1" * 64},
                {"image": "remote-ops/gateway:" + source, "source_commit": source, "image_id": "sha256:" + "2" * 64},
            ]
            (image_dir / "MANIFEST.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")
            (image_dir / "SOURCE-COMMIT.txt").write_text(source + "\n", encoding="ascii")
            (runtime_root / "docker-compose.yml").write_text("services: {}\n", encoding="ascii")
            (runtime_root / ".env").write_text(
                "FE012_21_IMAGE_REVISION=" + source + "\n"
                "FE012_21_PACKAGE_PROVENANCE_FILE=provenance.txt\n"
                "FE012_21_HOST_BACKEND_DATABASE_URL=mysql://synthetic\n"
                "FE012_21_HOST_GATEWAY_DATABASE_URL=mysql://synthetic\n"
                "FE012_21_EVENT_CAPABILITIES=v1,receipt,manual_hold\n",
                encoding="ascii",
            )
            (runtime_root / "provenance.txt").write_text("source_commit=" + source + "\n", encoding="ascii")
            compose_services = {}
            for name, (family, command) in commands.items():
                compose_services[name] = {
                    "image": "remote-ops/api:" + source if family == "api" else "remote-ops/gateway:" + source,
                    "command": command,
                    "environment": {
                        "EVENT_CONTRACT_VERSION": "v1",
                        "FE012_21_EVENT_CONTRACT_VERSION": "v1",
                        "FE012_21_EVENT_CAPABILITIES": "v1,receipt,manual_hold",
                    },
                }
            compose_json = package.parent / (package.name + "-compose.json")
            compose_json.write_text(json.dumps({"services": compose_services}), encoding="utf-8")
            fake_bin = package.parent / (package.name + "-fake-bin")
            fake_bin.mkdir()
            fake_log = package.parent / (package.name + "-docker.log")
            docker = fake_bin / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                "printf '%s\\n' \"$*\" >> \"$FAKE_DOCKER_LOG\"\n"
                "case \"$*\" in *version*) echo 'Docker Compose version v2.40.3' ;; *'config --format json'*) cat \"$FAKE_COMPOSE_JSON\" ;; esac\n"
                "exit 0\n",
                encoding="ascii",
            )
            docker.chmod(0o755)
            if flat:
                (package / "VERSION.json").write_text(json.dumps({
                    "schema_version": 2,
                    "layout": "flat-v2",
                    "product_version": "v2.0.0-rc.1",
                    "source_commit": source,
                }, sort_keys=True) + "\n", encoding="utf-8")
                (package / "SOURCE-COMMIT.txt").write_text(source + "\n", encoding="ascii")
                rows = []
                for path in sorted(package.rglob("*")):
                    if path.is_file() and path.name not in {"MANIFEST-SHA256.txt", ".env", "docker-compose.yml"}:
                        rows.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}")
                (package / "MANIFEST-SHA256.txt").write_text("\n".join(rows) + "\n", encoding="ascii")
            else:
                rows = []
                for path in sorted(package.rglob("*")):
                    if path.is_file() and path.name not in {"MANIFEST-SHA256.txt", ".env", "docker-compose.yml"}:
                        rows.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}")
                (package / "MANIFEST-SHA256.txt").write_text("\n".join(rows) + "\n", encoding="ascii")
            if corrupt_helper:
                (scripts / "runtime-layout.py").write_bytes(b"# corrupted helper\n")
            if corrupt_common:
                (scripts / "layout_common.sh").write_bytes(b"echo corrupted-common\n")
            environment = os.environ.copy()
            environment.update({
                "PATH": f"{fake_bin}:{environment.get('PATH', '')}",
                "FAKE_DOCKER_LOG": str(fake_log),
                "FAKE_COMPOSE_JSON": str(compose_json),
                "FAKE_VALIDATOR_LOG": str(validator_log),
                "EVENT_CONTRACT_VERSION": "v1",
                "FE012_21_EVENT_CONTRACT_VERSION": "v1",
                "FE012_21_EVENT_CAPABILITIES": "v1,receipt,manual_hold",
                "FE012_21_IMAGE_REVISION": source,
                "FE012_21_HOST_ROLE": "backend",
                "FE012_21_HOST_DATABASE_URL": "mysql://synthetic",
            })
            result = subprocess.run(["bash", str(scripts / "fe012-21-contract-preflight.sh"), "SERVICE", "--host-preflight"], cwd=runtime_root, env=environment, check=False, capture_output=True, text=True)
            if not corrupt_helper and not corrupt_common:
                self.assertTrue(validator_log.is_file(), result.stderr)
                self.assertEqual(validator_log.read_text(encoding="utf-8").strip(), str(runtime_root))
            return result

        with tempfile.TemporaryDirectory() as name:
            base = Path(name)
            flat = base / "flat"
            result = run_contract(flat, flat, flat=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((base / "flat-docker.log").is_file())
            self.assertIn("config --format json", (base / "flat-docker.log").read_text(encoding="utf-8"))
            damaged = base / "damaged"
            damaged_result = run_contract(damaged, damaged, flat=True, corrupt_helper=True)
            self.assertNotEqual(damaged_result.returncode, 0)
            self.assertIn("MANIFEST_HASH_MISMATCH", damaged_result.stderr)
            damaged_common = base / "damaged-common"
            damaged_common_result = run_contract(damaged_common, damaged_common, flat=True, corrupt_common=True)
            self.assertNotEqual(damaged_common_result.returncode, 0)
            self.assertIn("MANIFEST_HASH_MISMATCH", damaged_common_result.stderr)
            self.assertNotIn("corrupted-common", damaged_common_result.stderr)
            self.assertFalse((base / "damaged-common-docker.log").exists())
            self.assertFalse((base / "damaged-common-validator.log").exists())
            legacy = base / "legacy"
            legacy_result = run_contract(legacy, legacy / "deploy" / "p2-003", flat=False)
            self.assertNotEqual(legacy_result.returncode, 0)
            self.assertIn("config --format json", (base / "legacy-docker.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
