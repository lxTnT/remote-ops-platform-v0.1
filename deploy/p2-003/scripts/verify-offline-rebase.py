#!/usr/bin/env python3
"""Fail-closed verification for an offline-rebased Remote Ops image."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - image baseline is Python 3.12
    import tomli as tomllib

from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name
from pip._vendor.packaging.version import Version


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _controlled_files(project_root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if (project_root / 'ldap-dependencies.lock').is_file():
        result['ldap-dependencies.lock'] = _hash(project_root / 'ldap-dependencies.lock')
    wheelhouse = project_root / 'ldap-wheelhouse'
    if wheelhouse.is_dir():
        for path in sorted(wheelhouse.iterdir()):
            if path.is_symlink() or not path.is_file():
                raise RuntimeError('LDAP_DEPENDENCY_INPUT_INVALID')
            result[path.relative_to(project_root).as_posix()] = _hash(path)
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


def _verify_fe01221_preflight(
    manifest: dict[str, object], preflight_path: Path | None
) -> None:
    if preflight_path is None:
        raise RuntimeError("FE-012-21 preflight path is required")
    expected = manifest.get("fe01221_preflight_sha256")
    if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise RuntimeError(
            "source manifest FE-012-21 preflight SHA-256 is missing or malformed"
        )
    try:
        if preflight_path.is_symlink() or not preflight_path.is_file():
            raise RuntimeError(
                "FE-012-21 preflight is missing or not a regular non-symlink file"
            )
        if not os.access(preflight_path, os.X_OK):
            raise RuntimeError("FE-012-21 preflight is not executable")
        actual = _hash(preflight_path)
    except OSError:
        raise RuntimeError("FE-012-21 preflight file is unavailable") from None
    if actual != expected:
        raise RuntimeError("FE-012-21 preflight hash differs from source manifest")


def _verify_requirement_closure(
    requirement: Requirement,
    visited: set[tuple[str, tuple[str, ...]]],
) -> None:
    try:
        distribution = importlib.metadata.distribution(requirement.name)
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError(
            f"required dependency is not installed: {requirement.name}"
        ) from exc
    installed = Version(distribution.version)
    if installed not in requirement.specifier:
        raise RuntimeError(
            f"installed dependency does not satisfy pyproject: {requirement.name}"
        )

    requested_extras = tuple(sorted(requirement.extras))
    declared_extras = {
        canonicalize_name(value)
        for value in (distribution.metadata.get_all("Provides-Extra") or [])
    }
    missing_extras = {
        canonicalize_name(value) for value in requested_extras
    } - declared_extras
    if missing_extras:
        raise RuntimeError(
            f"installed dependency does not declare requested extras: {requirement.name}"
        )
    key = (canonicalize_name(requirement.name), requested_extras)
    if key in visited:
        return
    visited.add(key)

    marker_extras = requested_extras or ("",)
    for child_text in distribution.requires or []:
        child = Requirement(child_text)
        active = child.marker is None or any(
            child.marker.evaluate({"extra": extra}) for extra in marker_extras
        )
        if active:
            _verify_requirement_closure(child, visited)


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
    visited: set[tuple[str, tuple[str, ...]]] = set()
    for dependency in project.get("dependencies", []):
        requirement = Requirement(dependency)
        if requirement.marker is not None and not requirement.marker.evaluate({"extra": ""}):
            continue
        _verify_requirement_closure(requirement, visited)
    distributions = [
        distribution
        for distribution in importlib.metadata.distributions()
        if (distribution.metadata.get("Name") or "").lower().replace("_", "-")
        == distribution_name.lower().replace("_", "-")
    ]
    if len(distributions) != 1:
        raise RuntimeError("current project distribution count is not exactly one")


def _verify_ldap_dependencies(project_root: Path) -> None:
    if not (project_root / "app/auth/directory.py").is_file():
        return
    import zipfile

    lock = (project_root / "ldap-dependencies.lock").read_bytes()
    if (
        hashlib.sha256(lock).hexdigest()
        != "e1a5b087041cb3dac656fe051e753881905662f54f8a7b5902d5dc02dde18e4f"
    ):
        raise RuntimeError("LDAP_DEPENDENCY_LOCK_INVALID")
    for line in lock.decode("ascii").splitlines():
        requirement, separator, digest = line.partition(" --hash=sha256:")
        name, version = requirement.split("==")
        distribution = importlib.metadata.distribution(name)
        if not separator or distribution.version != version:
            raise RuntimeError("LDAP_DEPENDENCY_VERSION_INVALID")
        wheels = list(
            (project_root / "ldap-wheelhouse").glob(name + "-" + version + "-*.whl")
        )
        if len(wheels) != 1 or _hash(wheels[0]) != digest:
            raise RuntimeError("LDAP_DEPENDENCY_HASH_INVALID")
        with zipfile.ZipFile(wheels[0]) as archive:
            for member in archive.namelist():
                if member.endswith("/") or member.endswith(".dist-info/RECORD"):
                    continue
                target = Path(distribution.locate_file(member))
                if (
                    target.is_symlink()
                    or not target.is_file()
                    or target.read_bytes() != archive.read(member)
                ):
                    raise RuntimeError("LDAP_INSTALLED_FILE_MISMATCH")
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import ldap3,pyasn1,importlib.metadata as m; from pathlib import Path; "
            "assert Path(ldap3.__file__).resolve()==Path(m.distribution('ldap3').locate_file('ldap3/__init__.py')).resolve(); "
            "assert Path(pyasn1.__file__).resolve()==Path(m.distribution('pyasn1').locate_file('pyasn1/__init__.py')).resolve()",
        ],
        check=True,
    )


def _verify_console_scripts(pyproject_path: Path, distribution_name: str) -> None:
    config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    scripts = config["project"].get("scripts", {})
    if not isinstance(scripts, dict):
        raise RuntimeError("project.scripts is not a mapping")
    distribution = importlib.metadata.distribution(distribution_name)
    installed = {
        entry.name: entry.value
        for entry in distribution.entry_points
        if entry.group == "console_scripts"
    }
    for name, target in scripts.items():
        if not isinstance(name, str) or not isinstance(target, str):
            raise RuntimeError("project.scripts is not a string mapping")
        if installed.get(name) != target:
            raise RuntimeError(f"console script metadata differs from pyproject: {name}")
        executable = shutil.which(name)
        if executable is None:
            raise RuntimeError(f"console script executable is missing from PATH: {name}")
        executable_path = Path(executable)
        if not executable_path.is_file() or not os.access(executable_path, os.X_OK):
            raise RuntimeError(f"console script is not an executable file: {name}")


def verify(
    project_root: Path,
    manifest_path: Path,
    entrypoint_path: Path,
    distribution_name: str,
    runtime_env_path: Path | None = None,
    fe01221_preflight_path: Path | None = None,
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _verify_fe01221_preflight(manifest, fe01221_preflight_path)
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
    expected_runtime_env = manifest.get("runtime_env_sha256")
    if expected_runtime_env is not None:
        if runtime_env_path is None or not runtime_env_path.is_file():
            raise RuntimeError("runtime environment helper is missing")
        if _hash(runtime_env_path) != expected_runtime_env:
            raise RuntimeError("runtime environment helper differs from the current Git archive")

    pyproject_path = project_root / "pyproject.toml"
    _verify_dependencies(pyproject_path, distribution_name)
    _verify_ldap_dependencies(project_root)
    _verify_console_scripts(pyproject_path, distribution_name)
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
    parser.add_argument("--runtime-env", type=Path)
    parser.add_argument("--fe01221-preflight", type=Path, required=True)
    args = parser.parse_args()
    verify(
        args.project_root.resolve(),
        args.manifest.resolve(),
        args.entrypoint.resolve(),
        args.distribution,
        args.runtime_env.resolve() if args.runtime_env else None,
        args.fe01221_preflight,
    )
    print("RESULT: PASS")


if __name__ == "__main__":
    main()
