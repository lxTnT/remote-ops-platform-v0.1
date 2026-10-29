#!/usr/bin/env python3
"""Build a deterministic pure-Python wheel using only the Python standard library."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import re
import tomllib
import zipfile
from pathlib import Path, PurePosixPath


def _metadata_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _wheel_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name)


def _read_dynamic_version(project_root: Path, config: dict[str, object]) -> str:
    project = config["project"]
    assert isinstance(project, dict)
    version = project.get("version")
    if isinstance(version, str):
        return version

    tool = config.get("tool")
    if not isinstance(tool, dict):
        raise ValueError("dynamic project version has no tool.setuptools configuration")
    setuptools = tool.get("setuptools")
    if not isinstance(setuptools, dict):
        raise ValueError("dynamic project version has no tool.setuptools configuration")
    dynamic = setuptools.get("dynamic")
    if not isinstance(dynamic, dict):
        raise ValueError(
            "dynamic project version has no tool.setuptools.dynamic configuration"
        )
    version_config = dynamic.get("version")
    if not isinstance(version_config, dict) or not isinstance(
        version_config.get("attr"), str
    ):
        raise ValueError("dynamic project version attr is missing")
    module_name, attribute = version_config["attr"].rsplit(".", 1)
    module_file = project_root.joinpath(*module_name.split("."), "__init__.py")
    pattern = re.compile(
        rf"^{re.escape(attribute)}\s*=\s*['\"]([^'\"]+)['\"]\s*$", re.MULTILINE
    )
    match = pattern.search(module_file.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"unable to resolve dynamic version from {module_file}")
    return match.group(1)


def _record_digest(data: bytes) -> str:
    digest = (
        base64.urlsafe_b64encode(hashlib.sha256(data).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return f"sha256={digest}"


def _zip_info(path: str, mode: int = 0o644) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = mode << 16
    return info


def build_wheel(project_root: Path, output_directory: Path) -> Path:
    if (project_root / 'app/auth/directory.py').is_file():
        from native_build.ldap_dependencies import validate_ldap_inputs
        validate_ldap_inputs(project_root)
    config = tomllib.loads(
        (project_root / "pyproject.toml").read_text(encoding="utf-8")
    )
    project = config.get("project")
    if not isinstance(project, dict) or not isinstance(project.get("name"), str):
        raise ValueError("project.name is required")
    name = project["name"]
    version = _read_dynamic_version(project_root, config)
    dist_info = f"{_wheel_name(name)}-{version}.dist-info"
    wheel_path = output_directory / f"{_wheel_name(name)}-{version}-py3-none-any.whl"

    metadata_lines = [
        "Metadata-Version: 2.4",
        f"Name: {name}",
        f"Version: {version}",
    ]
    description = project.get("description")
    if isinstance(description, str):
        metadata_lines.append(f"Summary: {description}")
    requires_python = project.get("requires-python")
    if isinstance(requires_python, str):
        metadata_lines.append(f"Requires-Python: {requires_python}")
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list) or not all(
        isinstance(item, str) for item in dependencies
    ):
        raise ValueError("project.dependencies must be a string list")
    metadata_lines.extend(f"Requires-Dist: {item}" for item in dependencies)
    metadata = ("\n".join(metadata_lines) + "\n").encode("utf-8")

    wheel = b"Wheel-Version: 1.0\nGenerator: remote-ops-offline-wheel\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    files: dict[str, bytes] = {}
    for source in sorted((project_root / "app").rglob("*")):
        if (
            not source.is_file()
            or "__pycache__" in source.parts
            or source.suffix in {".pyc", ".pyo"}
        ):
            continue
        target = PurePosixPath(
            "app", *source.relative_to(project_root / "app").parts
        ).as_posix()
        files[target] = source.read_bytes()
    files[f"{dist_info}/METADATA"] = metadata
    files[f"{dist_info}/WHEEL"] = wheel

    scripts = project.get("scripts", {})
    if scripts:
        if not isinstance(scripts, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in scripts.items()
        ):
            raise ValueError("project.scripts must be a string mapping")
        entry_points = "[console_scripts]\n" + "".join(
            f"{key} = {value}\n" for key, value in sorted(scripts.items())
        )
        files[f"{dist_info}/entry_points.txt"] = entry_points.encode("utf-8")

    output_directory.mkdir(parents=True, exist_ok=True)
    record_path = f"{dist_info}/RECORD"
    record_buffer = io.StringIO(newline="")
    writer = csv.writer(record_buffer, lineterminator="\n")
    for path, data in sorted(files.items()):
        writer.writerow((path, _record_digest(data), len(data)))
    writer.writerow((record_path, "", ""))
    files[record_path] = record_buffer.getvalue().encode("utf-8")

    with zipfile.ZipFile(wheel_path, "w") as archive:
        for path, data in sorted(files.items()):
            archive.writestr(_zip_info(path), data)
    print(wheel_path)
    return wheel_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    build_wheel(args.project_root.resolve(), args.output_directory.resolve())


if __name__ == "__main__":
    main()
