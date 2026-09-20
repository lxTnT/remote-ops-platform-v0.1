from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).parents[2] / "deploy/p2-003/scripts/verify-offline-rebase.py"
SPEC = importlib.util.spec_from_file_location("verify_offline_rebase", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class FakeDistribution:
    def __init__(
        self,
        name: str,
        version: str,
        *,
        extras: tuple[str, ...] = (),
        requires: tuple[str, ...] = (),
        entry_points: tuple[importlib.metadata.EntryPoint, ...] = (),
    ) -> None:
        self.version = version
        self.requires = list(requires)
        self.entry_points = list(entry_points)
        self.metadata = Message()
        self.metadata["Name"] = name
        for extra in extras:
            self.metadata["Provides-Extra"] = extra


class DependencyClosureTests(unittest.TestCase):
    def _pyproject(self) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "pyproject.toml"
        path.write_text(
            """
[project]
name = "current-project"
version = "1.0"
requires-python = ">=3.10"
dependencies = ["demo[standard]==1.0"]
""".strip(),
            encoding="utf-8",
        )
        return path

    def _verify(self, distributions: dict[str, FakeDistribution]) -> None:
        def lookup(name: str) -> FakeDistribution:
            try:
                return distributions[name.lower()]
            except KeyError as exc:
                raise importlib.metadata.PackageNotFoundError(name) from exc

        with (
            patch.object(MODULE.importlib.metadata, "distribution", side_effect=lookup),
            patch.object(
                MODULE.importlib.metadata,
                "distributions",
                return_value=[distributions["current-project"]],
            ),
        ):
            MODULE._verify_dependencies(self._pyproject(), "current-project")

    def test_requested_extra_dependency_closure_passes(self) -> None:
        self._verify(
            {
                "current-project": FakeDistribution("current-project", "1.0"),
                "demo": FakeDistribution(
                    "demo",
                    "1.0",
                    extras=("standard",),
                    requires=('extra-child>=2; extra == "standard"',),
                ),
                "extra-child": FakeDistribution("extra-child", "2.1"),
            }
        )

    def test_missing_requested_extra_dependency_fails_closed(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "extra-child"):
            self._verify(
                {
                    "current-project": FakeDistribution("current-project", "1.0"),
                    "demo": FakeDistribution(
                        "demo",
                        "1.0",
                        extras=("standard",),
                        requires=('extra-child>=2; extra == "standard"',),
                    ),
                }
            )

    def test_undeclared_requested_extra_fails_closed(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "does not declare requested extras"):
            self._verify(
                {
                    "current-project": FakeDistribution("current-project", "1.0"),
                    "demo": FakeDistribution("demo", "1.0"),
                }
            )


class ConsoleScriptTests(unittest.TestCase):
    def _pyproject(self) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "pyproject.toml"
        path.write_text(
            '[project]\r\nname = "current-project"\r\nversion = "1.0"\r\n'
            '[project.scripts]\r\ncurrent-worker = "app.worker:main"\r\n',
            encoding="utf-8",
        )
        return path

    def _distribution(self, target: str = "app.worker:main") -> FakeDistribution:
        return FakeDistribution(
            "current-project",
            "1.0",
            entry_points=(
                importlib.metadata.EntryPoint(
                    name="current-worker", value=target, group="console_scripts"
                ),
            ),
        )

    def test_declared_console_script_requires_executable_file(self) -> None:
        with (
            patch.object(
                MODULE.importlib.metadata, "distribution", return_value=self._distribution()
            ),
            patch.object(MODULE.shutil, "which", return_value=None),
        ):
            with self.assertRaisesRegex(RuntimeError, "missing from PATH"):
                MODULE._verify_console_scripts(self._pyproject(), "current-project")

    def test_console_script_metadata_must_match_pyproject(self) -> None:
        with patch.object(
            MODULE.importlib.metadata,
            "distribution",
            return_value=self._distribution("app.other:main"),
        ):
            with self.assertRaisesRegex(RuntimeError, "metadata differs"):
                MODULE._verify_console_scripts(self._pyproject(), "current-project")


class FE01221PreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        (self.project / "app").mkdir(parents=True)
        (self.project / "alembic").mkdir()
        (self.project / "pyproject.toml").write_text(
            '[project]\r\nname = "current-project"\r\nversion = "1.0"\r\n',
            encoding="utf-8",
        )
        (self.project / "alembic.ini").write_text("[alembic]\r\n", encoding="utf-8")
        (self.project / "app" / "__init__.py").write_text("", encoding="utf-8")
        (self.project / "alembic" / "env.py").write_text("", encoding="utf-8")
        self.entrypoint = self.root / "entrypoint.sh"
        self.entrypoint.write_text("#!/bin/sh\r\nexit 0\r\n", encoding="utf-8")
        self.preflight = self.root / "fe012-21-contract-preflight"
        self.preflight.write_text("#!/bin/sh\r\nset -eu\r\n", encoding="utf-8")
        self.manifest = self.root / "manifest.json"
        self.expected_hash = MODULE._hash(self.preflight)
        self._write_manifest()

    def _write_manifest(self, *, preflight_hash: object = "valid") -> None:
        manifest: dict[str, object] = {
            "files": MODULE._controlled_files(self.project),
            "entrypoint_sha256": MODULE._hash(self.entrypoint),
        }
        if preflight_hash == "valid":
            manifest["fe01221_preflight_sha256"] = self.expected_hash
        elif preflight_hash is not None:
            manifest["fe01221_preflight_sha256"] = preflight_hash
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")

    def _verify(self, preflight: Path | None = None) -> None:
        with (
            patch.object(MODULE, "_verify_dependencies"),
            patch.object(MODULE, "_verify_console_scripts"),
            patch.object(
                MODULE.subprocess,
                "run",
                side_effect=[
                    type(
                        "Completed",
                        (),
                        {"stdout": str(self.project / "app" / "__init__.py")},
                    )(),
                    None,
                ],
            ),
            patch.object(MODULE.os, "access", return_value=True),
        ):
            MODULE.verify(
                self.project,
                self.manifest,
                self.entrypoint,
                "current-project",
                fe01221_preflight_path=preflight,
            )

    def test_correct_manifest_hash_and_executable_file_pass(self) -> None:
        self._verify(self.preflight)

    def test_missing_direct_argument_fails_with_clear_error(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "preflight.*required"):
            self._verify()

    def test_cli_rejects_symlink_to_valid_preflight_without_resolving_it(self) -> None:
        preflight_link = self.root / "fe012-21-contract-preflight-link"
        simulated_link = False
        try:
            preflight_link.symlink_to(self.preflight)
        except (OSError, NotImplementedError):
            # Model link resolution when the Windows host prohibits symlink creation.
            preflight_link.write_bytes(self.preflight.read_bytes())
            simulated_link = True

        original_resolve = Path.resolve
        original_is_symlink = Path.is_symlink

        def resolve_path(path: Path, *args: object, **kwargs: object) -> Path:
            if path == preflight_link:
                return self.preflight
            return original_resolve(path, *args, **kwargs)

        def classify_symlink(path: Path, *args: object, **kwargs: object) -> bool:
            if path == preflight_link:
                return True
            return original_is_symlink(path, *args, **kwargs)

        argv = [
            str(SCRIPT),
            "--project-root",
            str(self.project),
            "--manifest",
            str(self.manifest),
            "--entrypoint",
            str(self.entrypoint),
            "--distribution",
            "current-project",
            "--fe01221-preflight",
            str(preflight_link),
        ]
        with (
            patch.object(sys, "argv", argv),
            patch.object(Path, "resolve", autospec=True, side_effect=resolve_path),
            patch.object(
                Path, "is_symlink", autospec=True, side_effect=classify_symlink
            ),
            patch.object(MODULE.os, "access", return_value=True),
            patch.object(MODULE, "_verify_dependencies"),
            patch.object(MODULE, "_verify_console_scripts"),
            patch.object(
                MODULE.subprocess,
                "run",
                side_effect=[
                    type(
                        "Completed",
                        (),
                        {"stdout": str(self.project / "app" / "__init__.py")},
                    )(),
                    None,
                ],
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "preflight.*regular"):
                MODULE.main()
        if simulated_link:
            self.assertEqual(preflight_link.read_bytes(), self.preflight.read_bytes())

    def test_old_script_content_fails_hash_check(self) -> None:
        self.preflight.write_text("#!/bin/sh\r\nexit 73\r\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "preflight.*hash"):
            self._verify(self.preflight)

    def test_missing_manifest_hash_fails_closed(self) -> None:
        self._write_manifest(preflight_hash=None)
        with self.assertRaisesRegex(RuntimeError, "preflight.*SHA-256"):
            self._verify(self.preflight)

    def test_malformed_manifest_hash_fails_closed(self) -> None:
        self._write_manifest(preflight_hash="A" * 64)
        with self.assertRaisesRegex(RuntimeError, "preflight.*SHA-256"):
            self._verify(self.preflight)

    def test_missing_file_fails_closed(self) -> None:
        self.preflight.unlink()
        with self.assertRaisesRegex(RuntimeError, "preflight.*regular"):
            self._verify(self.preflight)

    def test_symlink_fails_closed(self) -> None:
        with patch.object(
            Path,
            "is_symlink",
            autospec=True,
            side_effect=lambda path: path == self.preflight,
        ):
            with self.assertRaisesRegex(RuntimeError, "preflight.*regular"):
                self._verify(self.preflight)

    def test_non_executable_file_fails_closed(self) -> None:
        with (
            patch.object(
                MODULE.os,
                "access",
                side_effect=lambda path, mode: (
                    False if Path(path) == self.preflight else True
                ),
            ),
            patch.object(MODULE, "_verify_dependencies"),
            patch.object(MODULE, "_verify_console_scripts"),
        ):
            with self.assertRaisesRegex(RuntimeError, "preflight.*executable"):
                MODULE.verify(
                    self.project,
                    self.manifest,
                    self.entrypoint,
                    "current-project",
                    fe01221_preflight_path=self.preflight,
                )


if __name__ == "__main__":
    unittest.main()
