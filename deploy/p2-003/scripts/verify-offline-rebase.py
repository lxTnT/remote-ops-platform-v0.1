#!/usr/bin/env python3
"""Fail-closed verification for an offline-rebased Remote Ops image."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import subprocess
import sys
import tomllib
from pathlib import Path

from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.version import Version


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _controlled_files(project_root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for relative in ("pyproject.toml", "alembic.ini"):
        path = project_root / relative
        if path.is_file():
            result[relative] = _hash(path)
    for root_name in ("app", "alembic"):
        root = project_root / root_name
        for path in sorted(root.rglob("*")):
            if (
                not path.is_file()
                or "__pycache__" in path.parts
                or path.suffix in {".pyc", ".pyo"}
            ):
                continue
            result[path.relative_to(project_root).as_posix()] = _hash(path)
    return result


def _verify_dependencies(pyproject_path: Path, distribution_name: str) -> None:
    config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = config["project"]
    requires_python = project.get("requires-python")
    if requires_python:
        from pip._vendor.packaging.specifiers import SpecifierSet

        if Version(".".join(map(str, sys.version_info[:3]))) not in SpecifierSet(
            requires_python
        ):
            raise RuntimeError(
                "current Python does not satisfy project.requires-python"
            )
    for dependency in project.get("dependencies", []):
        requirement = Requirement(dependency)
        if requirement.marker is not None and not requirement.marker.evaluate():
            continue
        installed = Version(importlib.metadata.version(requirement.name))
        if installed not in requirement.specifier:
            raise RuntimeError(
                f"installed dependency does not satisfy pyproject: {requirement.name}"
            )
    distributions = [
        distribution
        for distribution in importlib.metadata.distributions()
        if (distribution.metadata.get("Name") or "").lower().replace("_", "-")
        == distribution_name.lower().replace("_", "-")
    ]
    if len(distributions) != 1:
        raise RuntimeError("current project distribution count is not exactly one")


def verify(
    project_root: Path,
    manifest_path: Path,
    entrypoint_path: Path,
    distribution_name: str,
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_files = manifest.get("files")
    if not isinstance(expected_files, dict) or not expected_files:
        raise RuntimeError("source manifest files mapping is missing")
    actual_files = _controlled_files(project_root)
    if actual_files != expected_files:
        raise RuntimeError(
            "controlled source set or hash differs from the current Git archive"
        )
    if _hash(entrypoint_path) != manifest.get("entrypoint_sha256"):
        raise RuntimeError("entrypoint hash differs from the current Git archive")

    _verify_dependencies(project_root / "pyproject.toml", distribution_name)
    imported = subprocess.run(
        [sys.executable, "-c", "import app; print(app.__file__)"],
        cwd=project_root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    try:
        Path(imported).resolve().relative_to((project_root / "app").resolve())
    except ValueError as exc:
        raise RuntimeError(
            "app import does not resolve to the current controlled source tree"
        ) from exc
    subprocess.run([sys.executable, "-m", "pip", "check"], check=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--entrypoint", type=Path, required=True)
    parser.add_argument("--distribution", required=True)
    args = parser.parse_args()
    verify(
        args.project_root.resolve(),
        args.manifest.resolve(),
        args.entrypoint.resolve(),
        args.distribution,
    )
    print("RESULT: PASS")


if __name__ == "__main__":
    main()
