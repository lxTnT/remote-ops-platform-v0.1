from __future__ import annotations

import importlib.metadata
import importlib.util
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
    ) -> None:
        self.version = version
        self.requires = list(requires)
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


if __name__ == "__main__":
    unittest.main()
