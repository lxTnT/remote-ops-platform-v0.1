from __future__ import annotations

import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from native_build.contracts import NativeBuildError  # noqa: E402
from native_build.jar import REQUIRED_CLASSES, validate_production_jar  # noqa: E402


SOURCE = "a" * 40


def make_jar(root: Path, *, source: str = SOURCE, poc: bool = False, tests: int = 125) -> Path:
    production = root / "gateway" / "guacamole-extension" / "production"
    target = production / "target"
    reports = target / "surefire-reports"
    reports.mkdir(parents=True)
    (reports / "TEST-native.xml").write_text(
        f'<testsuite tests="{tests}" failures="0" errors="0" skipped="1" />',
        encoding="utf-8",
    )
    jar = target / "remote-ops-guacamole-extension-0.1.0.jar"
    entries = {
        "META-INF/MANIFEST.MF": f"Manifest-Version: 1.0\nRemoteOps-Source-Commit: {source}\n",
        "guac-manifest.json": (
            "org.apache.guacamole.remoteops.ProductionAuthenticationProvider "
            "org.apache.guacamole.remoteops.ProductionTunnelEventListener"
        ),
    }
    entries.update({name: "class" for name in REQUIRED_CLASSES})
    if poc:
        entries["org/apache/guacamole/remoteops/poc/Bad.class"] = "class"
    with zipfile.ZipFile(jar, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return jar


class ProductionJarValidatorTests(unittest.TestCase):
    def test_validates_manifest_classes_and_surefire(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            jar = make_jar(root)
            result = validate_production_jar(jar, SOURCE, root / "gateway/guacamole-extension/production")
            self.assertEqual(result["surefire_tests"], 125)
            self.assertEqual(len(result["sha256"]), 64)

    def test_rejects_poc_entry_and_source_mismatch(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            jar = make_jar(root, poc=True)
            with self.assertRaises(NativeBuildError) as raised:
                validate_production_jar(jar, SOURCE, root / "gateway/guacamole-extension/production")
            self.assertEqual(raised.exception.code, "PRODUCTION_JAR_INVALID")

            jar = make_jar(root / "other")
            with self.assertRaises(NativeBuildError):
                validate_production_jar(
                    jar,
                    "b" * 40,
                    (root / "other" / "gateway/guacamole-extension/production"),
                )

    def test_rejects_insufficient_surefire_tests(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            jar = make_jar(root, tests=124)
            with self.assertRaises(NativeBuildError) as raised:
                validate_production_jar(jar, SOURCE, root / "gateway/guacamole-extension/production")
            self.assertEqual(raised.exception.code, "PRODUCTION_JAR_INVALID")


if __name__ == "__main__":
    unittest.main()
